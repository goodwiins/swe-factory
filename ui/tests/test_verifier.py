"""Acceptance criterion 12: the Verifier view."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import ACTIVE, EXPECTED_BLOCK, PR_OPEN, Factory, Running
from dom import render
from factory_ui.readers import verifier


@pytest.mark.parametrize(
    "content,expected",
    [
        ("off\n", ("off", None)),
        ("shadow\n", ("shadow", None)),
        ("gate 2026-11-25\n", ("gate", "2026-11-25")),
        (None, ("off", None)),
        ("full speed ahead\n", ("off", None)),
        ("gate 2026-13-45\n", ("off", None)),
        ("gate\n", ("off", None)),
        ("gate 2026-11-25 extra\n", ("off", None)),
        ("shadow off\n", ("off", None)),
        ("  shadow  \n", ("shadow", None)),
    ],
)
def test_verify_mode_follows_the_helper(
    factory: Factory, content: str | None, expected: tuple
) -> None:
    f = factory.root / "verify.mode"
    f.unlink()
    if content is not None:
        f.write_text(content)
    assert verifier.verify_mode(factory.root) == expected


def test_backtests_block_counts(factory: Factory) -> None:
    assert verifier.count_backtests(factory.root) == EXPECTED_BLOCK


def test_backtests_block_without_file(factory: Factory) -> None:
    (factory.root / "verify-backtest.jsonl").unlink()
    block = verifier.count_backtests(factory.root)
    assert block["rows"] == 0 and block["verdict"] == {}


def test_api_verifier(running: Running) -> None:
    data = running.get("/api/verifier").json()
    assert data["mode"] == {"mode": "shadow", "since": None}
    assert data["backtests"] == EXPECTED_BLOCK
    assert len(data["rows"]) == 6
    assert data["skipped"] == 2
    first = data["rows"][0]
    for key in (
        "job",
        "verdict",
        "why",
        "flags",
        "flip",
        "overclaim",
        "revised",
        "expect",
        "match",
        "owner_verdict",
        "owner_note",
        "at",
        "proof",
    ):
        assert key in first
    assert "review" not in first
    assert data["rows"][4]["flags"] is None  # an older row without flags
    rounds = {(r["job"], r["round"]): r for r in data["rounds"]}
    assert rounds == {
        (ACTIVE, "1"): {
            "job": ACTIVE,
            "round": "1",
            "respec": None,
            "field": "verify_runs",
            "mode": "gate",
            "verdict": "CHANGES",
            "why": "flip",
            "diff_finding": True,
        },
        (PR_OPEN, "1"): {
            "job": PR_OPEN,
            "round": "1",
            "respec": None,
            "field": "verify_shadow",
            "mode": "shadow",
            "verdict": "PASS",
            "why": "flip",
            "diff_finding": False,
        },
    }


def test_rendered_verifier(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/verifier").json()
    out = render("verifier", data, tmp_path)
    text = out["text"]
    assert "recomputed from this Mac's files" in text
    assert "flagged_on_expected_pass" in text
    assert "diff-finding" in text
    assert "flagged-pass" in text
    data["rounds"] = []
    assert "no verify runs recorded" in render("verifier", data, tmp_path)["text"]


def test_rounds_archived_by_a_respec_are_listed(
    factory: Factory, tmp_path: Path
) -> None:
    import json

    from conftest import start

    path = factory.root / "jobs" / ACTIVE / "job.json"
    doc = json.loads(path.read_text())
    doc["cache"]["pre_respec"] = {
        "1": {
            "verify_runs": {"1": {"verdict": "PASS", "why": "flip", "mode": "gate"}},
            "verdicts": {"1": {}},
        },
        "2": {"verdicts": {"1": {}}},  # no verify rounds: left out
    }
    path.write_text(json.dumps(doc))
    for running in start(factory):
        data = running.get("/api/verifier").json()
    old = [r for r in data["rounds"] if r["respec"] is not None]
    assert old == [
        {
            "job": ACTIVE,
            "round": "1",
            "respec": "1",
            "field": "verify_runs",
            "mode": "gate",
            "verdict": "PASS",
            "why": "flip",
            "diff_finding": False,
        }
    ]
    assert "1 (before re-spec 1)" in render("verifier", data, tmp_path)["text"]


def test_non_ascii_round_key_does_not_break_the_view(factory: Factory) -> None:
    import json

    from conftest import start

    path = factory.root / "jobs" / ACTIVE / "job.json"
    doc = json.loads(path.read_text())
    # "²".isdigit() is True, but int("²") raises.
    doc["cache"]["verify_runs"]["\u00b2"] = {"verdict": "PASS"}
    doc["cache"]["verdicts"]["\u00b2"] = {}
    doc["cache"]["pre_respec"] = {"1": {"verify_runs": {"\u00b2": {}}}}
    path.write_text(json.dumps(doc))
    for running in start(factory):
        ver = running.get("/api/verifier")
        detail = running.get(f"/api/jobs/{ACTIVE}")
    assert ver.status == 200 and detail.status == 200
    rounds = [(r["job"], r["round"]) for r in ver.json()["rounds"]]
    assert (ACTIVE, "1") in rounds
    assert all(r != "\u00b2" for _, r in rounds)


def test_respec_archives_sort_naturally() -> None:
    entry = {"verify_runs": {"1": {"verdict": "PASS"}}, "verify_shadow": {}}
    job = {"id": "j", "verify_pre_respec": {k: entry for k in ("10", "2", "1.2", "1")}}
    order = [r["respec"] for r in verifier.round_rows([job])]
    assert order == ["1", "1.2", "2", "10"]


def test_flags_that_are_not_a_list_show_as_none(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: a backtest row whose flags is a number, an object or a
    string serves as [] and renders "-", not an exception or its letters."""
    import json

    from conftest import start

    rows = [{"job": f"2026-01-2{i}-bt-odd", "verdict": "PASS", "flags": f} for i, f in enumerate((5, {"a": 1}, "ab"))]
    (factory.root / "verify-backtest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    for running in start(factory):
        data = running.get("/api/verifier").json()
    assert [r["flags"] for r in data["rows"]] == [[], [], []]
    data["rounds"] = []
    html = render("verifier", data, tmp_path)["html"]
    for r in rows:
        assert f'{r["job"]}</a></td><td><span class="badge v-pass">PASS</span></td><td>-</td><td>-</td>' in html
    # The cell itself copes with a raw non-list value too.
    data["rows"] = [dict(data["rows"][0], flags=5), dict(data["rows"][1], flags={"toString": 1}), dict(data["rows"][2], flags="ab")]
    html = render("verifier", data, tmp_path)["html"]
    assert "a, b" not in html
    for r in rows:
        assert f'{r["job"]}</a></td><td><span class="badge v-pass">PASS</span></td><td>-</td><td>-</td>' in html


def test_non_finite_values_count_as_the_helper_counts(factory: Factory, running: Running) -> None:
    """GOO-828: the helper's backtest count (plain json.loads) accepts NaN
    and Infinity, so the recomputed block counts such a row too. The row
    list still skips it, and no NaN reaches the response."""
    (factory.root / "verify-backtest.jsonl").write_text(
        '{"job": "x", "verdict": "PASS", "score": NaN}\n{"job": "y", "verdict": "CHANGES", "t": 1e999}\n'
    )
    res = running.get("/api/verifier")
    data = res.json()
    assert data["backtests"]["rows"] == 2
    assert data["backtests"]["verdict"] == {"PASS": 1, "CHANGES": 1}
    assert data["rows"] == [] and data["skipped"] == 2
    assert b"NaN" not in res.body and b"Infinity" not in res.body


def _set_cache(factory: Factory, job: str, **fields: object) -> None:
    import json

    path = factory.root / "jobs" / job / "job.json"
    doc = json.loads(path.read_text())
    doc["cache"].update(fields)
    path.write_text(json.dumps(doc))


def test_skips_and_plan_disputes_are_no_runs(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: the helper records a skipped verify run (skipped, no
    verdict) and a disputed plan (plan_disputed) in verify_shadow. The
    per-round table names them instead of listing a run with no verdict."""
    from conftest import start

    shadow = {
        "1": {"verdict": "PASS", "why": "flip", "mode": "shadow", "flags": []},
        "2": {"skipped": "not needed: Kind docs", "head": "abc", "skipped_head": "abc"},
        "3": {"plan_disputed": "the plan misses the error path"},
    }
    _set_cache(factory, PR_OPEN, verify_shadow=shadow)
    for running in start(factory):
        data = running.get("/api/verifier").json()
    rounds = {r["round"]: r for r in data["rounds"] if r["job"] == PR_OPEN}
    assert rounds["2"]["verdict"] is None and rounds["2"]["skipped"] == "not needed: Kind docs"
    assert rounds["3"]["verdict"] is None and rounds["3"]["plan_disputed"] == "the plan misses the error path"
    assert "skipped" not in rounds["1"] and "plan_disputed" not in rounds["1"]
    text = render("verifier", data, tmp_path)["text"]
    assert "skipped: not needed: Kind docs" in text
    assert "plan disputed: the plan misses the error path" in text


def test_verdict_why_and_mode_must_be_text(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: a cached verdict, why or mode that is not a string is
    dropped, so the page never prints or converts an object."""
    from conftest import ESCALATED, start

    _set_cache(factory, ESCALATED, verify_runs={"1": {"verdict": {"toString": 1}, "why": [1], "mode": {}}})
    for running in start(factory):
        data = running.get("/api/verifier").json()
        detail = running.get(f"/api/jobs/{ESCALATED}").json()
    (row,) = [r for r in data["rounds"] if r["job"] == ESCALATED]
    assert (row["verdict"], row["why"], row["mode"]) == (None, None, None)
    (rd,) = detail["rounds"]
    v = rd["verify"]
    assert (v["verdict"], v["why"], v["mode"]) == (None, None, None)
    assert "Verify runs per round" in render("verifier", data, tmp_path)["text"]
    out = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
    assert "Round 1 verify (gate)" in out["text"]
