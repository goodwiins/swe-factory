"""Verifier v1, build step 1: the plan, the pin, `decisions`, `lenses`,
`verify-mode`, the verify fields of `set` and `reopen`, and the spec-writer
and policy text (VERIFIER-SPEC.md sections 3, 6.1, 6.4, 6.7, 6.9).

The numbers in the docstrings are the tests of section 9.1.

Run from the checkout: ./run-tests.sh test_verify_s1.py
"""
import datetime as dt
import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from test_factory import BIN, F, FakeLinear, as_owner, call, jobs, make_job, recorded_note  # noqa: F401

STAGE = BIN.parent.parent  # mirrors ~/.claude
SYS_PY = "/usr/bin/python3"


class FakeLabels(FakeLinear):
    """FakeLinear with the issue labels `F decisions` reads in gate mode."""

    def __init__(self):
        super().__init__()
        self.labels: dict[str, list[str]] = {}
        self.label_calls = 0
        self.labels_down = False

    def issue_labels(self, linear):
        self._check()
        self.label_calls += 1
        if self.labels_down:
            raise F.StoreError("Linear unreachable: test offline")
        return list(self.labels.get(linear, []))


@pytest.fixture
def vjobs(jobs, tmp_path, monkeypatch):
    """The `jobs` fixture plus every verify path under tmp_path, and a store
    that knows issue labels. The mode starts off (no verify.mode file)."""
    for name, rel in (("VERIFY_DIR", "verify"), ("VERIFY_PRIV", "verify-private"),
                      ("VERIFY_LIB", "lib"), ("VERIFY_MODE_FILE", "verify.mode"),
                      ("VERIFY_BACKTEST", "verify-backtest.jsonl"),
                      ("VERIFY_TIKTOKEN_CACHE", "cache/tiktoken")):
        monkeypatch.setattr(F, name, tmp_path / rel)
    monkeypatch.setattr(F, "STORE", FakeLabels())
    return jobs


def set_mode(text):
    F.VERIFY_MODE_FILE.write_text(text + "\n")


VERIFICATION = """## Verification
Kind: bug
Reproducible: yes
Proof: pytest
Surface: GET /api/v1/research/projects/{id}/citations

### On the base code
1. Call the route for a project with two fixture citations.
2. It answers 500.

### With the change
1. The same call.
2. It answers 200 with both citations.
"""


def spec_text(verification=VERIFICATION, decisions="None.", context="Lives in citations.py."):
    return (f"# T\n\n> Feature: x\n\n## Context\n{context}\n\n## Acceptance criteria\n1. x\n\n"
            f"{verification}\n## Out of scope\nx\n\n## Decisions needed\n{decisions}\n")


def write_spec(jobs, jid, **kw):
    (jobs / jid / "spec.md").write_text(spec_text(**kw))


# ------------------------------------------------------------ parsing --

def test_verification_section_parses_every_field():
    """9.1 test 1, with a stable spec_sha (the SHA-256 of the section body)."""
    plan = F.verify_plan_text(spec_text())
    assert plan["problems"] == []
    assert (plan["kind"], plan["reproducible"], plan["reason"], plan["proof"]) == (
        "bug", "yes", None, "pytest")
    assert plan["surface"] == "GET /api/v1/research/projects/{id}/citations"
    assert plan["surface_404"] is False
    body = F.section(spec_text(), "Verification")
    assert plan["spec_sha"] == hashlib.sha256(body.encode()).hexdigest()
    # Stable: other sections, the section's place and CRLF line ends do not
    # change it; a changed step does.
    assert F.verify_plan_text(spec_text(context="Rewritten.", decisions="1. **Q?** P6."))[
        "spec_sha"] == plan["spec_sha"]
    assert F.verify_plan_text(spec_text().replace("\n", "\r\n"))["spec_sha"] == plan["spec_sha"]
    assert F.verify_plan_text(spec_text(VERIFICATION.replace("500", "502")))[
        "spec_sha"] != plan["spec_sha"]
    # Bold labels, code spans, case, a by-design reason, a 404 surface.
    pw = ("## Verification\n**Kind:** `Behaviour`\nReproducible: No (No-Existing-Surface)\n"
          "Proof: playwright\nSurface: `/visual-test/chat-export` (404 on the base)\n\n"
          "### Why not\nThe export menu has nothing to drive on the base.\n")
    p = F.verify_plan_text(spec_text(pw))
    assert p["problems"] == []
    assert (p["kind"], p["reproducible"], p["reason"], p["proof"]) == (
        "behaviour", "no", "no-existing-surface", "playwright")
    assert (p["surface"], p["surface_404"]) == ("/visual-test/chat-export", True)
    none = "## Verification\n- Kind: none\n- Reproducible: no\n- Proof: none\n\n### Why not\nDocs only.\n"
    p = F.verify_plan_text(spec_text(none))
    assert p["problems"] == [] and p["kind"] == "none"


@pytest.mark.parametrize("verification,needle", [
    (None, "section is missing"),
    (VERIFICATION.replace("Kind: bug", "Kind: feature"), "Kind must be one of"),
    (VERIFICATION.replace("Kind: bug", "Kind: bug | behaviour | none"), "Kind must be one of"),
    (VERIFICATION.replace("Kind: bug\n", ""), "Kind must be one of"),
    (VERIFICATION.replace("Reproducible: yes\n", ""), "Reproducible must be"),
    (VERIFICATION.replace("Reproducible: yes", "Reproducible: maybe"), "Reproducible must be"),
    (VERIFICATION.replace("Proof: pytest", "Proof: none"), "needs Proof"),
    (VERIFICATION.replace("Proof: pytest", "Proof: jest"), "needs Proof"),
    (VERIFICATION.replace("Proof: pytest\n", ""), "needs Proof"),
    (VERIFICATION.replace("Surface: GET /api/v1/research/projects/{id}/citations", "Surface:"),
     "needs a Surface"),
    (VERIFICATION.split("### On the base code")[0] + "### With the change\n1. x\n",
     "'### On the base code'"),
    (VERIFICATION.split("### With the change")[0] + "### With the change\n\n", "'### With the change'"),
    ("## Verification\nKind: bug\nReproducible: no\nProof: pytest\n\n### Why not\nx\n",
     "needs a reason"),
    ("## Verification\nKind: bug\nReproducible: no (flaky)\nProof: pytest\n\n### Why not\nx\n",
     "needs a reason"),
    ("## Verification\nKind: behaviour\nReproducible: no (no-runner)\nProof: none\n",
     "'### Why not'"),
    ("## Verification\nKind: none\nReproducible: no\nProof: none\n", "'### Why not'"),
    ("## Verification\nKind: none\nProof: vitest-ish\n\n### Why not\nx\n", "Proof must be one of"),
])
def test_verification_section_problems(verification, needle):
    """9.1 test 2: every problem of section 6.4."""
    text = spec_text(verification) if verification is not None else spec_text("")
    probs = F.verify_plan_text(text)["problems"]
    assert any(needle in p for p in probs), probs


# ---------------------------------------------------------- decisions --

BAD = VERIFICATION.replace("Proof: pytest", "Proof: none")


def test_decisions_gate_exits_2_and_shadow_keeps_its_exit_code(vjobs, monkeypatch, capsys):
    """9.1 test 3: the same malformed spec; mode off does not read the section."""
    make_job(vjobs, "j", phase="spec", round=0, created="2026-11-26T09:00:00")
    write_spec(vjobs, "j", verification=BAD)
    set_mode("gate 2026-11-25")
    assert call(F.cmd_decisions, "j") == 2
    out = json.loads(capsys.readouterr().out)
    assert out["error"].startswith("spec.md Verification: ") and "needs Proof" in out["error"]
    write_spec(vjobs, "j", verification="")  # a missing section too
    assert call(F.cmd_decisions, "j") == 2
    assert "section is missing" in json.loads(capsys.readouterr().out)["error"]
    set_mode("shadow")
    write_spec(vjobs, "j", verification=BAD)
    assert call(F.cmd_decisions, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["needed"] == [] and any("needs Proof" in p for p in out["verify_problems"])
    write_spec(vjobs, "j", verification=BAD, decisions="1. **Charge for exports?** P6.")
    assert call(F.cmd_decisions, "j") == 1
    assert json.loads(capsys.readouterr().out)["verify_problems"]
    assert "verify_pin" not in F.STORE.docs["j"]
    # Mode off: neither Linear nor the section is read; the output is today's.
    F.VERIFY_MODE_FILE.unlink()
    F.STORE.offline = True
    monkeypatch.setattr(F, "verify_plan", lambda job: pytest.fail("off read the section"))
    write_spec(vjobs, "j", verification="")
    assert call(F.cmd_decisions, "j") == 0
    assert json.loads(capsys.readouterr().out) == {"needed": []}


def test_decisions_refuses_kind_none_on_a_bug_labelled_issue(vjobs, capsys):
    """9.1 test 4, in gate mode; Linear down exits 4."""
    set_mode("gate 2026-11-25")
    make_job(vjobs, "j", phase="spec", round=0, linear="GOO-7")
    none = "## Verification\nKind: none\nReproducible: no\nProof: none\n\n### Why not\nx\n"
    write_spec(vjobs, "j", verification=none)
    F.STORE.labels["GOO-7"] = ["factory", "Bug"]
    assert call(F.cmd_decisions, "j") == 2
    assert "issue is labelled Bug: Kind must be bug" in capsys.readouterr().out
    assert "verify_pin" not in F.STORE.docs["j"]
    F.STORE.labels["GOO-7"] = ["factory"]
    assert call(F.cmd_decisions, "j") == 0  # no Bug label: Kind none is fine
    capsys.readouterr()
    # Kind bug never asks Linear for labels.
    make_job(vjobs, "b", phase="spec", round=0, linear="GOO-8")
    write_spec(vjobs, "b")
    F.STORE.labels["GOO-8"] = ["Bug"]
    calls = F.STORE.label_calls
    assert call(F.cmd_decisions, "b") == 0 and F.STORE.label_calls == calls
    # Linear down while reading the labels: exit 4, never a verdict.
    make_job(vjobs, "k", phase="spec", round=0, linear="GOO-9")
    write_spec(vjobs, "k", verification=none)
    F.STORE.labels_down = True
    assert call(F.cmd_decisions, "k") == 4
    # Linear down before anything: the job load exits 4 too.
    F.STORE.labels_down, F.STORE.offline = False, True
    assert call(F.cmd_decisions, "k") == 4


@pytest.mark.parametrize("mode", ["shadow", "gate 2026-11-25"])
def test_decisions_pins_the_plan_only_on_exit_0(vjobs, mode, capsys):
    """9.1 test 5: exit 1 and a plan with problems pin nothing; exit 0 pins
    {kind, reproducible, reason, proof, surface, surface_404, spec_sha, at}
    once, in the spec stage only."""
    set_mode(mode)
    make_job(vjobs, "j", phase="spec", round=0)
    write_spec(vjobs, "j", decisions="1. **Charge for exports?** P6. Recommend: no.")
    assert call(F.cmd_decisions, "j") == 1
    assert "verify_pin" not in F.STORE.docs["j"]
    write_spec(vjobs, "j")
    assert call(F.cmd_decisions, "j") == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["verify_pin"] == "pinned"
    pin = F.STORE.docs["j"]["verify_pin"]
    assert set(pin) == {"kind", "reproducible", "reason", "proof", "surface", "surface_404",
                        "spec_sha", "at"}
    assert (pin["kind"], pin["reproducible"], pin["proof"], pin["surface_404"]) == (
        "bug", "yes", "pytest", False)
    assert pin["spec_sha"] == F.verify_plan("j")["spec_sha"]
    rev = F.STORE.docs["j"]["rev"]
    assert call(F.cmd_decisions, "j") == 0  # the same plan again: kept, nothing written
    assert json.loads(capsys.readouterr().out)["verify_pin"] == "kept"
    assert F.STORE.docs["j"]["rev"] == rev and F.STORE.docs["j"]["verify_pin"] == pin
    # Past the spec stage nothing is pinned: the job folder is open to agents.
    make_job(vjobs, "late", phase="build", round=1)
    write_spec(vjobs, "late")
    assert call(F.cmd_decisions, "late") == 0
    assert json.loads(capsys.readouterr().out)["verify_pin"].startswith("not pinned")
    assert "verify_pin" not in F.STORE.docs["late"]


def test_decisions_refuses_a_section_changed_after_the_pin(vjobs, capsys):
    """Supports 9.1 test 6 (the verify-env half is step 2): after the spec
    stage F decisions never re-pins, and a changed section is a gate
    refusal. Fix round 1 of the final review (s1 minor 1): while the job is
    still in its spec stage (a resume re-ran the spec writer), a changed,
    well-formed section is pinned again."""
    set_mode("gate 2026-11-25")
    make_job(vjobs, "j", phase="spec", round=0)
    write_spec(vjobs, "j")
    assert call(F.cmd_decisions, "j") == 0
    d = F.load("j")
    assert F.verify_pin_changed(d) is None
    write_spec(vjobs, "j", verification=VERIFICATION.replace("Proof: pytest", "Proof: vitest"))
    assert "only F reopen --to spec re-pins" in F.verify_pin_changed(d)
    capsys.readouterr()
    assert call(F.cmd_decisions, "j") == 0
    assert json.loads(capsys.readouterr().out)["verify_pin"] == "re-pinned"
    assert F.STORE.docs["j"]["verify_pin"]["proof"] == "vitest"
    assert call(F.cmd_decisions, "j") == 0
    assert json.loads(capsys.readouterr().out)["verify_pin"] == "kept"
    F.STORE.docs["j"]["phase"] = "build"
    write_spec(vjobs, "j", verification=VERIFICATION.replace("Proof: pytest", "Proof: playwright"))
    assert call(F.cmd_decisions, "j") == 2
    assert "changed since it was pinned" in capsys.readouterr().out
    assert F.STORE.docs["j"]["verify_pin"]["proof"] == "vitest"
    set_mode("shadow")
    assert call(F.cmd_decisions, "j") == 0
    assert any("changed since it was pinned" in p
               for p in json.loads(capsys.readouterr().out)["verify_problems"])
    assert F.STORE.docs["j"]["verify_pin"]["proof"] == "vitest"


# ------------------------------------------------------------- reopen --

PIN = {"kind": "bug", "reproducible": "yes", "reason": None, "proof": "pytest",
       "surface": "GET /x", "surface_404": False, "spec_sha": "5" * 64, "at": "2026-11-25T10:00:00"}


def test_reopen_to_spec_clears_the_pin_and_verify_reproducible(vjobs, tmp_path):
    """9.1 test 7: the next F decisions pins again."""
    set_mode("shadow")
    make_job(vjobs, "j", phase="escalated", kind="POLICY", round=0, escalated_stage="spec",
             verify_pin=PIN, verify_reproducible="no:" + "5" * 64,
             verify_shadow={"1": {"skipped": "budget"}})
    (tmp_path / "a.md").write_text("Owner: it answers 500 today; 200 after.")
    recorded_note("j", tmp_path / "a.md")
    assert call(F.cmd_reopen, "j", ["--to", "spec", "--note", str(tmp_path / "a.md")]) == 0
    d = F.load("j")
    assert "verify_pin" not in d and "verify_reproducible" not in d
    # History stays, archived with the old spec's rounds (gap N1, review minors).
    assert "verify_shadow" not in d
    assert d["pre_respec"]["1"]["verify_shadow"] == {"1": {"skipped": "budget"}}
    write_spec(vjobs, "j")
    assert call(F.cmd_decisions, "j") == 0
    assert F.STORE.docs["j"]["verify_pin"]["spec_sha"] == F.verify_plan("j")["spec_sha"]


def test_reopen_clears_the_verify_waiver(vjobs, tmp_path):
    """9.1 test 60: verify_ok and verify_shots lapse when the code may change;
    the pin stays outside a spec reopen."""
    h = "a" * 40
    note = tmp_path / "n.md"
    note.write_text("CI failed")
    make_job(vjobs, "j", phase="pr-open", pr=5, pushed_head=h, verify_pin=PIN,
             verify_ok=f"waived:{h}", verify_shots=2, verify_reproducible="no:" + "5" * 64)
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", str(note)]) == 0
    d = F.load("j")
    assert "verify_ok" not in d and "verify_shots" not in d
    assert d["verify_pin"] == PIN and d["verify_reproducible"] == "no:" + "5" * 64
    make_job(vjobs, "a", phase="pr-open", pr=6, verify_ok=f"waived:{h}", verify_shots=2)
    # An ordinary CI failure note cannot stand in for the owner's decision.
    approve = ["--to", "approve", "--note", str(note)]
    before = F.load("a")
    assert call(F.cmd_reopen, "a", approve) == 1
    assert F.load("a") == before
    note.write_text("Proceed with the reviewed change.")
    recorded_note("a", note)
    assert call(F.cmd_reopen, "a", approve) == 0
    d = F.load("a")  # the code stays: an answer to a [needs decision] PR
    assert d["verify_ok"] == f"waived:{h}" and d["verify_shots"] == 2


# ----------------------------------------------------------- by design --

@pytest.mark.parametrize("reason,files,want", [
    ("no-runner", ["terminal/src/index.js"], "no-runner"),
    ("no-runner", ["terminal/src/index.js", "backend/src/api/x.py"], None),
    ("no-runner", ["frontend/src/lib/x.ts"], None),
    ("needs-live-service", ["backend/src/api/x.py"], "needs-live-service"),
    ("timing-or-load", ["frontend/src/lib/x.ts"], "timing-or-load"),
    ("flaky", ["terminal/x.js"], None),
])
def test_no_runner_is_ignored_when_backend_or_frontend_changed(reason, files, want):
    """9.1 test 8 (the rule verify-env applies, section 6.2 step 5)."""
    d = {"verify_pin": dict(PIN, reproducible="no", reason=reason)}
    assert F.verify_by_design(d, files) == want


def test_owner_no_counts_only_for_the_pinned_spec():
    d = {"verify_pin": PIN, "verify_reproducible": "no:" + "5" * 64}
    assert F.verify_by_design(d, ["backend/a.py"]) == "owner"
    d["verify_reproducible"] = "no:" + "6" * 64  # given for an earlier spec
    assert F.verify_by_design(d, ["backend/a.py"]) is None
    assert F.verify_by_design({}, ["backend/a.py"]) is None


# ------------------------------------------------------------- lenses --

def lenses_out(jid, capsys):
    capsys.readouterr()
    assert call(F.cmd_lenses, jid) == 0
    return json.loads(capsys.readouterr().out)


def test_lenses_lists_verify_only_when_needed(vjobs, monkeypatch, capsys):
    """9.1 test 9: gate mode and a job created on or after the gate date;
    not in shadow; never for Kind: none."""
    monkeypatch.setattr(F, "changed_files", lambda d: ["backend/src/api/x.py"])
    monkeypatch.setattr(F, "xmodel_available", lambda job: None)
    make_job(vjobs, "new", phase="review", created="2026-11-25T08:00:00", verify_pin=PIN)
    make_job(vjobs, "old", phase="review", created="2026-11-24T23:59:00", verify_pin=PIN)
    make_job(vjobs, "none", phase="review", created="2026-11-26T08:00:00",
             verify_pin=dict(PIN, kind="none"))
    make_job(vjobs, "beh", phase="review", created="2026-11-26T08:00:00",
             verify_pin=dict(PIN, kind="behaviour", reproducible="no", reason="needs-live-service"))
    make_job(vjobs, "nopin", phase="review", created="2026-11-26T08:00:00")
    out = lenses_out("new", capsys)  # mode off
    assert "verify" not in out["lenses"]
    assert out["verify"] == {"mode": "off", "kind": "bug", "reproducible": "yes",
                             "proof": "pytest", "need": False}
    set_mode("shadow")
    out = lenses_out("new", capsys)
    assert "verify" not in out["lenses"] and out["verify"]["mode"] == "shadow"
    set_mode("gate 2026-11-25")
    out = lenses_out("new", capsys)
    assert out["lenses"] == ["code", "security", "verify"] and out["verify"]["need"] is True
    assert "verify" in lenses_out("beh", capsys)["lenses"]  # by design: still recorded
    for jid in ("old", "none", "nopin"):
        out = lenses_out(jid, capsys)
        assert "verify" not in out["lenses"] and out["verify"]["need"] is False, jid
    assert lenses_out("nopin", capsys)["verify"]["kind"] is None


def test_set_lenses_refuses_a_round_without_verify_when_needed(vjobs, monkeypatch):
    """9.1 test 10, first half."""
    set_mode("gate 2026-11-25")
    make_job(vjobs, "j", phase="review", round=1, created="2026-11-25T10:00:00", verify_pin=PIN)
    assert call(F.cmd_set, "j", ["lenses:1=code,security"]) == 1
    assert call(F.cmd_set, "j", ["lenses:1=code,security,xmodel,verify"]) == 0
    assert F.load("j")["lenses_round"]["1"][-1] == "verify"
    # The other gates read the same rule.
    probs = F.lens_problems(["code", "security"], [], "2", need_verify=True)
    assert probs == ["round 2 lacks the required lens(es) verify"]
    assert F.lens_problems(["code", "security"], [], "2") == []


def test_set_lenses_refuses_a_weaker_local_mode(vjobs, capsys):
    """9.1 test 10, second half: a round of the job recorded verify, and this
    Mac is off or shadow."""
    make_job(vjobs, "j", phase="review", round=2, created="2026-11-25T10:00:00", verify_pin=PIN,
             lenses_round={"1": ["code", "security", "verify"]})
    for mode in (None, "shadow"):
        if mode:
            set_mode(mode)
        assert call(F.cmd_set, "j", ["lenses:2=code,security,verify"]) == 1
        assert "weaker than the job's" in capsys.readouterr().err
    set_mode("gate 2026-11-26")  # this Mac's gate date is later: the recorded lens still binds
    assert call(F.cmd_set, "j", ["lenses:2=code,security"]) == 1
    assert call(F.cmd_set, "j", ["lenses:2=code,security,verify"]) == 0
    # Outside gate mode a session never records the lens on a fresh job.
    set_mode("shadow")
    make_job(vjobs, "s", phase="review", round=1, verify_pin=PIN)
    assert call(F.cmd_set, "s", ["lenses:1=code,security,verify"]) == 1
    assert call(F.cmd_set, "s", ["lenses:1=code,security"]) == 0


# --------------------------------------------------------- verify-mode --

def test_verify_mode_only_the_owner_sets_it(vjobs, monkeypatch, capsys):
    """9.1 test 11: `gate` stores the date."""
    assert F.verify_mode() == ("off", None)
    assert call(F.cmd_verify_mode, []) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "off", "since": None}
    for argv in (["shadow"], ["gate"], ["off"]):  # stdin is no terminal: a session
        assert call(F.cmd_verify_mode, argv) == 1
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop")
    monkeypatch.setattr(F.sys, "stdin", type("T", (), {"isatty": lambda self: True})())
    assert call(F.cmd_verify_mode, ["gate"]) == 1  # a session with a terminal
    assert not F.VERIFY_MODE_FILE.exists()
    as_owner(monkeypatch)
    for bad in (["on"], ["gate", "--since"], ["gate", "--since", "2026-13-01"],
                ["gate", "--since", "yesterday"], ["shadow", "--since", "2026-11-25"],
                ["gate", "2026-11-25"]):
        assert call(F.cmd_verify_mode, bad) == 2, bad
    assert not F.VERIFY_MODE_FILE.exists()
    capsys.readouterr()
    assert call(F.cmd_verify_mode, ["shadow"]) == 0
    assert F.VERIFY_MODE_FILE.read_text() == "shadow\n" and F.verify_mode() == ("shadow", None)
    assert call(F.cmd_verify_mode, ["gate"]) == 0
    today = dt.date.today().isoformat()
    assert F.VERIFY_MODE_FILE.read_text() == f"gate {today}\n"
    assert call(F.cmd_verify_mode, ["gate", "--since", "2026-11-20"]) == 0
    assert F.verify_mode() == ("gate", "2026-11-20")
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "mode": "gate", "since": "2026-11-20"}
    assert call(F.cmd_verify_mode, ["off"]) == 0 and F.verify_mode() == ("off", None)


@pytest.mark.parametrize("text", ["", "gate", "gate 2026-02-30", "GATE 2026-11-25", "shadow now",
                                  "on"])
def test_malformed_verify_mode_text_is_an_error(vjobs, text, capsys):
    """Section 6.4, GOO-863 (4): an absent file is off; unknown text is an
    error, not a silent off (a typo used to switch the gate off)."""
    assert F.verify_mode() == ("off", None)
    set_mode(text)
    with pytest.raises(SystemExit) as e:
        F.verify_mode()
    assert e.value.code == 2 and "verify.mode" in capsys.readouterr().err
    # The owner can still set a mode over it.
    F.VERIFY_MODE_FILE.unlink()
    assert F.verify_mode() == ("off", None)


def test_unreadable_verify_mode_is_an_error_and_doctor_names_it(vjobs, capsys):
    """GOO-863 (4): a mode file that cannot be read is an error too; doctor
    reports it as a problem instead of stopping."""
    F.VERIFY_MODE_FILE.mkdir(parents=True)
    with pytest.raises(SystemExit):
        F.verify_mode()
    doc = F.verify_doctor()
    assert doc["mode"] is None and any("verify.mode" in x for x in doc["problems"]), doc
    F.VERIFY_MODE_FILE.rmdir()
    set_mode("gate yesterday")
    doc = F.verify_doctor()
    assert any("verify.mode" in x for x in doc["problems"]), doc


def test_kind_none_on_a_source_change_needs_the_owner(vjobs, monkeypatch, capsys):
    """GOO-863 (4): `Kind: none` skipped the verify lens whatever the change
    touched. In gate mode, a job pinned Kind: none whose change touches
    backend/ or frontend/ source is refused until the owner accepts it for
    that spec (F set <job> verify_none_ok=yes)."""
    set_mode("gate 2026-11-25")
    make_job(vjobs, "none", phase="review", round=1, created="2026-11-26T08:00:00",
             verify_pin=dict(PIN, kind="none"), lenses_round={"1": ["code", "security"]})
    d = F.load("none")
    src = ["backend/src/api/x.py", "docs/x.md"]
    assert F.verify_none_problem(d, src).startswith(
        "Kind: none, but the change touches backend/src/api/x.py"), F.verify_none_problem(d, src)
    for quiet in (["backend/tests/unit/test_x.py", "docs/x.md", "frontend/AGENTS.md", "backend/README.md"], []):
        assert F.verify_none_problem(d, quiet) is None, quiet
    assert F.verify_none_problem(dict(d, verify_pin=PIN), src) is None   # Kind bug: the lens runs
    assert F.verify_none_problem(dict(d, created="2026-11-24T08:00:00"), src) is None   # before the gate
    # The approval gate names it.
    monkeypatch.setattr(F, "changed_files", lambda d, include_rename_sources=False: src)
    monkeypatch.setattr(F, "repair_head_problem", lambda d, h: None)
    assert any(x.startswith("Kind: none, but") for x in F.approval_problems(d, "c" * 40, "APPROVE\n"))
    # Only the owner accepts it, for the pinned spec.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop")
    assert call(F.cmd_set, "none", ["verify_none_ok=yes"]) == 1
    as_owner(monkeypatch)
    assert call(F.cmd_set, "none", ["verify_none_ok=maybe"]) == 2
    assert call(F.cmd_set, "none", ["verify_none_ok=yes"]) == 0
    d = F.load("none")
    assert d["verify_none_ok"] == "yes:" + "5" * 64 and F.verify_none_problem(d, src) is None
    assert not any(x.startswith("Kind: none, but") for x in F.approval_problems(d, "c" * 40, "APPROVE\n"))
    # A re-pinned spec needs a new answer.
    d["verify_pin"] = dict(PIN, kind="none", spec_sha="6" * 64)
    assert F.verify_none_problem(d, src)
    # Shadow and off never refuse.
    set_mode("shadow")
    assert F.verify_none_problem(F.load("none") | {"verify_none_ok": None}, src) is None


# ------------------------------------------------------- owner fields --

def test_only_the_owner_sets_verify_ok_reproducible_and_review(vjobs, monkeypatch):
    """9.1 test 59."""
    h = "a" * 40
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"headRefOid": h}), ""))
    make_job(vjobs, "j", phase="pr-open", pr=5, verify_pin=PIN)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop")
    for pair in ("verify_ok=waived", "verify_ok=null", "verify_reproducible=no",
                 "verify_reproducible=null", "verify_review=real", "verify_shots=x",
                 "verify_shots=²"):
        assert call(F.cmd_set, "j", [pair]) == 1, pair
    for pair in ("verify_pin=x", "verify_runs=x", "verify_shadow=x"):
        assert call(F.cmd_set, "j", [pair]) == 2, pair  # the helper keeps them
    assert call(F.cmd_set, "j", ["verify_shots=3", "model_verify=opus-5"]) == 0
    d = F.load("j")
    assert (d["verify_shots"], d["model_verify"]) == (3, "opus-5")
    assert not {"verify_ok", "verify_reproducible", "verify_review"} & set(d)
    as_owner(monkeypatch)
    for pair in ("verify_ok=yes", "verify_reproducible=yes", "verify_review=maybe",
                 "verify_pin=x"):
        assert call(F.cmd_set, "j", [pair]) == 2, pair
    assert call(F.cmd_set, "j", ["verify_ok=waived", "verify_reproducible=no",
                                 "verify_review=false-alarm"]) == 0
    d = F.load("j")
    assert d["verify_ok"] == f"waived:{h}"
    assert d["verify_reproducible"] == "no:" + "5" * 64
    assert d["verify_review"] == "false-alarm"
    assert call(F.cmd_set, "j", ["verify_ok=null", "verify_reproducible=null",
                                 "verify_review=null"]) == 0
    d = F.load("j")
    assert d["verify_ok"] is None and d["verify_reproducible"] is None and d["verify_review"] is None
    make_job(vjobs, "nopin", phase="pr-open", pr=6)
    assert call(F.cmd_set, "nopin", ["verify_reproducible=no"]) == 1  # nothing pinned
    make_job(vjobs, "nopr", phase="review")
    assert call(F.cmd_set, "nopr", ["verify_ok=waived"]) == 1  # a waiver names the PR head


# --------------------------------------------------------- constants --

def test_verify_constants():
    """Section 6.1 and the limits of section 4.7."""
    assert F.VERIFY_LENS == "verify"
    assert F.VERIFY_PORT_LO > F.PORT_HI and F.VERIFY_PORT_HI - F.VERIFY_PORT_LO + 1 == 200
    assert 9 not in F.VERIFY_DENY_PORTS and {3000, 5432, 54324, 8010} <= set(F.VERIFY_DENY_PORTS)
    assert not any(F.VERIFY_PORT_LO <= p <= F.VERIFY_PORT_HI for p in F.VERIFY_DENY_PORTS)
    assert F.VERIFY_COMMITTED_FLIP is False and F.VERIFY_MUTANT_GATE is True   # GOO-863 (3)
    assert F.VERIFY_BYDESIGN_ATTEMPT is True
    assert (F.VERIFY_CALL_MAX, F.VERIFY_ATTEMPTS, F.VERIFY_CALLS_MAX, F.VERIFY_RUNS_MAX) == (
        540, 2, 12, 8)
    assert F.VERIFY_TIMEOUT == {"pytest": 120, "vitest": 120, "playwright": 240}
    assert F.VERIFY_TEST_INFRA.search("backend/tests/conftest.py")
    assert F.VERIFY_TEST_INFRA.search("frontend/app/visual-test/x/page.tsx")
    assert not F.VERIFY_TEST_INFRA.search("backend/src/api/x.py")
    assert F.VERIFY_NEXT_BUILD_ERR.search("[WebServer] ⨯ ./app/x/page.tsx:3:1")
    assert not F.VERIFY_NEXT_BUILD_ERR.search("[WebServer] [browser] Error: Module not found")
    assert F.VERIFY_INSTRUCTION_FILES.search("frontend/AGENTS.md")


# ------------------------------------------------------ text and CLI --

def test_spec_writer_and_policy_text():
    """Section 6.9: the spec writer's template and rules (section 3.1), and
    the P6 sentence (section 3.2, D2: no new rule)."""
    sw = (STAGE / "agents" / "factory-spec-writer.md").read_text()
    tpl = sw.split("## Write spec.md", 1)[1].split("## Rules", 1)[0]
    assert tpl.index("## Acceptance criteria") < tpl.index("## Verification") < tpl.index(
        "## Out of scope")
    for s in ("### On the base code", "### With the change", "### Why not",
              "Kind: bug | behaviour | none", "(404 on the base)", "NEXT_PUBLIC_VISUAL_TEST_FIXTURES",
              "What is observed today, and what should be observed instead?", *F.VERIFY_NOREPRO):
        assert s in " ".join(sw.split()), s
    policy = (STAGE / "factory" / "policy.md").read_text()
    p6 = policy.split("**P6 Product.**", 1)[1].split("- **P7", 1)[0]
    assert ("It also covers an issue that does not let the spec writer state what is observed "
            "today and what should be observed instead.") in " ".join(p6.split())
    assert "P8" not in policy


def test_cli_verify_mode_on_the_system_python(tmp_path):
    """9.1 test 66 still holds, and the helper runs on /usr/bin/python3 (3.9
    on the other Mac): help lists verify-mode; a session cannot set it."""
    if not Path(SYS_PY).exists():
        pytest.skip("no /usr/bin/python3")
    env = {**os.environ, "HOME": str(tmp_path)}  # the helper's FACTORY is under this HOME
    res = subprocess.run([SYS_PY, str(BIN / "factory")], capture_output=True, text=True, env=env)
    assert res.returncode == 0 and "verify-mode" in res.stdout and "pr-comment" in res.stdout
    res = subprocess.run([SYS_PY, str(BIN / "factory"), "verify-mode"], capture_output=True,
                         text=True, env=env)
    assert res.returncode == 0 and json.loads(res.stdout) == {"mode": "off", "since": None}
    res = subprocess.run([SYS_PY, str(BIN / "factory"), "verify-mode", "shadow"],
                         capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert res.returncode == 1 and "only the owner" in res.stderr
    assert not (tmp_path / ".claude" / "factory" / "verify.mode").exists()
