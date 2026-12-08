"""GOO-883: the lease store, a git ref with compare-and-swap writes for
leases and parallel claims. Every test uses a local bare repository as the
origin; nothing reaches the network.

Run: ./run-tests.sh test_lease_store.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from test_factory import F, as_owner, call, git_repo, jobs, load_module, make_job, sh  # noqa: F401

if not hasattr(F, "STORE_REF"):
    pytest.skip("the helper under test has no lease store (FACTORY_BIN names an older one)",
                allow_module_level=True)

BIN = Path(__file__).resolve().parent.parent / "bin"
REF = "refs/factory-state/store"
ON = "on 2 2026-11-26"


@pytest.fixture
def store(jobs, tmp_path, monkeypatch):
    """The lease store on, over a local bare origin; the session is A."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "profile_names", lambda: [F.DEFAULT_REPO])
    monkeypatch.setattr(F, "_STORE_SNAP", {})
    monkeypatch.setattr(F, "_STORE_HELD", set())
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "A")
    (tmp_path / "lease-store").write_text("on\n")
    return wt


def origin_oid(wt: Path) -> str:
    out = sh("git", "ls-remote", "origin", REF, cwd=wt)
    return out.split("\t")[0] if out else ""


def read_doc(wt: Path) -> dict:
    with F.repo_ctx(F.DEFAULT_REPO):
        return F.store_read()[1]


def put_lease(wt: Path, job: str, session: str, host: str = "mini", age: int = 0,
              ttl: int | None = None, **extra) -> None:
    """Write a store lease for `session` straight to the origin."""
    t = int(time.time()) - age
    ttl = F.LEASE_STALE if ttl is None else ttl

    def change(doc):
        doc["leases"][job] = {"session": F._store_hash(session), "host": F._store_hash(host),
                              "since": t, "beat": t, "expires": t + ttl, **extra}
        return doc
    with F.repo_ctx(F.DEFAULT_REPO):
        F.store_update(change)


def count_git(monkeypatch) -> list:
    calls = []
    real = F._store_run

    def spy(args, *a, **k):
        calls.append(list(args))
        return real(args, *a, **k)
    monkeypatch.setattr(F, "_store_run", spy)
    return calls


def slow_receive(origin: Path, seconds: float = 1.0) -> None:
    """A pre-receive hook that holds every push, so concurrent pushes all pass
    the client's check against the same advertised value."""
    hook = origin / "hooks" / "pre-receive"
    hook.write_text(f"#!/bin/sh\ncat >/dev/null\nsleep {seconds}\n")
    hook.chmod(0o755)


# ---------------------------------------------------- the compare-and-swap --

def test_push_is_a_compare_and_swap_on_the_ref(store):
    with F.repo_ctx(F.DEFAULT_REPO):
        assert F.store_read() == (None, {"v": 1, "leases": {}, "claims": {}})
        a = F._store_push(None, {"leases": {}, "claims": {"x": {"claimed_at": 1}}})
        assert a and origin_oid(store) == a
        assert F._store_push(None, {"leases": {}, "claims": {}}) is None   # must not exist yet
        stale = F._store_push("0" * 40, {"leases": {}, "claims": {}})
        assert stale is None and origin_oid(store) == a                     # wrong expected value
        b = F._store_push(a, {"leases": {}, "claims": {}})
        assert b and b != a and origin_oid(store) == b
        assert F._store_push(a, {"leases": {}, "claims": {}}) is None       # a is no longer current
        oid, doc = F.store_read()
        assert oid == b and doc["claims"] == {} and doc["v"] == 1 and doc["nonce"]


def test_the_store_ignores_the_owners_signing_and_push_hooks(store):
    """commit.gpgSign and a pre-push hook in the checkout must not break or
    slow a store write."""
    sh("git", "config", "commit.gpgsign", "true", cwd=store)
    sh("git", "config", "gpg.program", "/nonexistent/gpg", cwd=store)
    hook = store / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with F.repo_ctx(F.DEFAULT_REPO):
        assert F._store_push(None, {"leases": {}, "claims": {}})


def test_two_writers_on_the_same_expected_value_exactly_one_wins(store, tmp_path):
    """The race the issue names: the server checks the expected value under
    the ref lock, so of four concurrent pushes from one state, one lands."""
    with F.repo_ctx(F.DEFAULT_REPO):
        base = F._store_push(None, {"leases": {}, "claims": {}})
    slow_receive(tmp_path / "origin.git")
    got: list = [None] * 4

    def writer(i):
        with F.repo_ctx(F.DEFAULT_REPO):
            got[i] = F._store_push(base, {"leases": {}, "claims": {f"j{i}": {"claimed_at": i}}})
    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    winners = [g for g in got if g]
    assert len(winners) == 1, got
    assert origin_oid(store) == winners[0]
    assert len(read_doc(store)["claims"]) == 1


def race(monkeypatch, sessions: list[str], body) -> dict:
    """Run body(d) for each session in its own thread, each with its own
    session id, all past their read of the store before any push."""
    who = threading.local()
    monkeypatch.setattr(F, "session_id", lambda: getattr(who, "sid", None))
    gate = threading.Barrier(len(sessions))
    real_push = F._store_push

    def push(expect, doc):
        try:
            gate.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        return real_push(expect, doc)
    monkeypatch.setattr(F, "_store_push", push)
    out: dict = {}

    def run(sid):
        who.sid = sid
        try:
            body(sid)
            out[sid] = 0
        except SystemExit as e:
            out[sid] = e.code
    threads = [threading.Thread(target=run, args=(s,)) for s in sessions]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return out


def test_two_sessions_taking_one_free_lease_exactly_one_holds_it(store, jobs, monkeypatch):
    """Linear shows the lease free to both (each read it before the other's
    write): the store lets one take it; the other exits 3, holding nothing."""
    make_job(jobs, "j")
    loaded = {s: F.load("j") for s in ("A", "B")}
    held = {}

    def take(sid):
        F.take_lease(loaded[sid])
        held[sid] = loaded[sid]["lease"]
    out = race(monkeypatch, ["A", "B"], take)
    assert sorted(out.values()) == [0, 3], out
    winner = next(s for s, c in out.items() if c == 0)
    lease = read_doc(store)["leases"]["j"]
    assert lease["session"] == F._store_hash(winner)
    assert held[winner]["store"]["expires"] == lease["expires"]
    loser = next(s for s in out if s != winner)
    assert loser not in held


def test_takeover_that_loses_to_a_renewal_exits_3(store, jobs, monkeypatch):
    """A stale lease is taken over with its own id as the expected value: the
    holder renewing first makes the takeover's push fail, and the re-read
    sees the lease live again."""
    put_lease(store, "j", "A", age=F.LEASE_STALE + 60)
    make_job(jobs, "j")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "B")
    d = F.load("j")
    real_push = F._store_push
    fired = []

    def push(expect, doc):
        if not fired:
            fired.append(1)
            put_lease(store, "j", "A")      # the holder's renewal lands first
        return real_push(expect, doc)
    monkeypatch.setattr(F, "_store_push", push)
    assert call(F.take_lease, d) == 3
    assert read_doc(store)["leases"]["j"]["session"] == F._store_hash("A")
    monkeypatch.setattr(F, "_store_push", real_push)
    put_lease(store, "j", "A", age=F.LEASE_STALE + 60)   # lapsed again: B takes it over
    assert call(F.take_lease, d) == 0
    assert read_doc(store)["leases"]["j"]["session"] == F._store_hash("B")


def test_a_live_store_lease_refuses_even_when_linear_shows_none(store, jobs):
    """B's take reached the store but its Linear write never landed: A sees a
    free lease in Linear and is still refused."""
    put_lease(store, "j", "B")
    d = make_job(jobs, "j")
    assert F.lease_state(d) == "free"
    assert call(F.take_lease, d) == 3
    assert d["lease"] is None


# ------------------------------------------------------- mixed versions --

def test_an_old_helpers_live_linear_lease_refuses_the_new_one(store, jobs):
    """A lease an old helper wrote (Linear only, no `store` field) is
    refused by the Linear check before the store is touched."""
    t = int(time.time())
    d = make_job(jobs, "j", lease={"session": "B", "host": "mini", "since": t, "beat": t,
                                   "expires": t + F.LEASE_STALE})
    assert call(F.take_lease, d) == 3
    assert origin_oid(store) == ""   # the store was never written


def test_an_old_helper_sees_the_new_helpers_lease_in_linear(store, jobs, tmp_path, monkeypatch):
    """The new helper keeps writing the lease to Linear: a helper without the
    store (an older version, or the store off) finds it live and exits 3."""
    d = make_job(jobs, "j")
    F.take_lease(d)
    F.save(d)
    assert F.load("j")["lease"]["session"] == "A" and F.load("j")["lease"]["store"]
    (tmp_path / "lease-store").write_text("off\n")            # behaves as an old helper
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "B")
    assert call(F.take_lease, F.load("j")) == 3


def test_the_store_is_off_by_default_and_then_runs_no_git(jobs, tmp_path, monkeypatch):
    calls = count_git(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "A")
    assert not (tmp_path / "lease-store").exists() and not F.lease_store_on()
    d = make_job(jobs, "j")
    F.take_lease(d)
    F.save(d)
    d["phase"] = "pr-open"
    F.save(d)
    assert calls == [] and "store" not in (F.load("j")["lease"] or {})


# ----------------------------------------------------------- failure modes --

def test_github_unreachable_fails_closed_with_exit_5(store, jobs, monkeypatch, capsys):
    sh("git", "remote", "set-url", "origin", str(store.parent / "gone.git"), cwd=store)
    make_job(jobs, "j")
    assert call(F.dispatch, ["claim", "j"]) == 5
    assert "lease store unreachable" in capsys.readouterr().err
    assert F.STORE.docs["j"]["lease"] is None      # no lease, no work


def test_a_malformed_store_fails_closed(store, jobs, capsys):
    with F.repo_ctx(F.DEFAULT_REPO):
        F._store_push(None, {"leases": [], "claims": {}})
    d = make_job(jobs, "j")
    assert call(F.take_lease, d) == 5
    assert "malformed" in capsys.readouterr().err


def put_raw(wt: Path, leases=None, claims=None) -> None:
    """Replace the store with a hand-written document, as an editor could."""
    with F.repo_ctx(F.DEFAULT_REPO):
        F._store_push(origin_oid(wt) or None, {"v": 1, "leases": leases or {}, "claims": claims or {}})


def live(**kw) -> dict:
    t = int(time.time())
    return {"session": F._store_hash("B"), "host": F._store_hash("mini"), "since": t, "beat": t,
            "expires": t + 3600, **kw}


BAD_ENTRIES = {
    "beat not a number": ({"j": live(beat="soon")}, {}),
    "since not a number": ({"j": live(since=[1])}, {}),
    "expires infinite": ({"j": {**live(), "expires": float("inf")}}, {}),
    "lease not a dict": ({"j": "B"}, {}),
    "session not a string": ({"j": live(session=7)}, {}),
    "claim not a dict": ({}, {"gone": "x"}),
    "claim a list": ({}, {"gone": [1]}),
    "claimed_at not a number": ({}, {"gone": {"claimed_at": "yesterday"}}),
    "claim without claimed_at": ({}, {"gone": {"predicted": ["a.py"]}}),
    "expires not a number": ({"j": live(expires="later")}, {}),   # read as 0 it would be takeable
}


@pytest.mark.parametrize("bad", sorted(BAD_ENTRIES))
def test_a_hand_edited_entry_is_malformed_exit_5_never_a_crash(store, jobs, capsys, bad):
    leases, claims = BAD_ENTRIES[bad]
    put_raw(store, leases, claims)
    make_job(jobs, "j")
    # A decision: the overlay never hands a bad value to lease_expiry (exit 6).
    assert call(lambda: [F.lease_expiry(d) for d in F.all_jobs(store=True)]) == 5
    assert "F lease-store reset" in capsys.readouterr().err
    assert call(F.take_lease, F.load("j")) == 5
    # F gc keeps the store and goes on with the rest of its work.
    capsys.readouterr()
    assert call(F.cmd_gc, True) == 0
    assert "keep the lease store of nous" in capsys.readouterr().out


def test_the_owner_resets_a_malformed_store_and_keeps_a_good_one(store, jobs, monkeypatch, capsys):
    put_raw(store, {"j": live(beat="soon")}, {"k": "x"})
    bad = origin_oid(store)
    assert call(F.dispatch, ["lease-store", "reset"]) == 1        # a session never resets it
    assert origin_oid(store) == bad
    as_owner(monkeypatch)
    capsys.readouterr()
    assert call(F.dispatch, ["lease-store", "reset"]) == 0
    assert json.loads(capsys.readouterr().out)["lease_store_reset"] == [F.DEFAULT_REPO]
    assert read_doc(store)["leases"] == {} and read_doc(store)["claims"] == {}
    put_lease(store, "j", "B")
    good = origin_oid(store)
    assert call(F.dispatch, ["lease-store", "reset"]) == 0        # well-formed: kept as it is
    assert json.loads(capsys.readouterr().out)["kept"] == [F.DEFAULT_REPO]
    assert origin_oid(store) == good


def test_a_non_numeric_linear_since_is_written_to_the_store_as_a_number(store, jobs):
    d = make_job(jobs, "j")
    F.take_lease(d)
    F.save(d)
    d = F.load("j")
    d["lease"]["since"] = "2026-12-07"          # a hand-edited Linear lease
    d["lease"]["store"] = None                   # the store is written again
    F.take_lease(d)
    assert isinstance(read_doc(store)["leases"]["j"]["since"], int)


def test_renewal_writes_the_store_only_every_15_minutes(store, jobs, monkeypatch):
    d = make_job(jobs, "j")
    F.take_lease(d)
    F.save(d)
    first = origin_oid(store)
    calls = count_git(monkeypatch)
    d = F.load("j")
    F.take_lease(d)                 # a renewal right after: Linear only
    F.save(d)
    assert calls == [] and origin_oid(store) == first
    d = F.load("j")
    d["lease"]["store"]["at"] -= F.STORE_RENEW_S + 1
    F.take_lease(d)                 # due: written to the store again
    assert origin_oid(store) != first
    assert d["lease"]["store"]["at"] >= int(time.time()) - 5


# ------------------------------------------------- release and hand-off --

def test_parking_drops_this_sessions_store_lease(store, jobs):
    d = make_job(jobs, "j")
    F.take_lease(d)
    F.save(d)
    assert "j" in read_doc(store)["leases"]
    d["phase"] = "pr-open"
    F.save(d)
    assert F.load("j")["lease"] is None and "j" not in read_doc(store)["leases"]


def test_release_is_a_compare_and_swap_and_keeps_another_sessions_lease(store, jobs, monkeypatch):
    make_job(jobs, "j")
    put_lease(store, "j", "B")             # B holds it in the store; Linear shows none
    assert call(F.dispatch, ["release", "j"]) == 3
    assert read_doc(store)["leases"]["j"]["session"] == F._store_hash("B")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "B")
    assert call(F.dispatch, ["release", "j"]) == 0
    assert "j" not in read_doc(store)["leases"]


def test_the_owner_releases_any_store_lease(store, jobs, monkeypatch):
    make_job(jobs, "j")
    put_lease(store, "j", "B")
    as_owner(monkeypatch)
    assert call(F.dispatch, ["release", "j"]) == 0
    assert "j" not in read_doc(store)["leases"]


def test_handoff_goes_through_the_store_to_the_next_claim(store, jobs, monkeypatch):
    make_job(jobs, "j")
    assert call(F.dispatch, ["claim", "j"]) == 0
    assert call(F.dispatch, ["handoff", "j"]) == 0
    lease = read_doc(store)["leases"]["j"]
    assert lease["handoff"] is True and lease["session"] is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "C")
    assert call(F.dispatch, ["claim", "j"]) == 0
    assert read_doc(store)["leases"]["j"]["session"] == F._store_hash("C")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "D")
    assert call(F.dispatch, ["claim", "j"]) == 3


def test_the_store_holds_hashes_not_session_ids_or_host_names(store, jobs):
    d = make_job(jobs, "j")
    F.take_lease(d)
    with F.repo_ctx(F.DEFAULT_REPO):
        oid = F.store_read()[0]
    raw = sh("git", "cat-file", "blob", f"{oid}:store.json", cwd=store)
    assert '"A"' not in raw and "mini" not in raw and F._store_hash("A") in raw


# ------------------------------------------- decisions: claims, admission --

def claim(d: dict, paths: list[str], at: int) -> dict:
    return {**d, "files": {"spec_sha": "s" * 8, "predicted": paths, "implied": [], "single": [],
                           "wide": [], "ui": False, "exclusive": False, "claimed_at": at}}


def test_two_claims_decided_on_one_store_state_only_the_first_lands(store, jobs, monkeypatch, capsys):
    """F files on two Macs at once: both decided on the same store state;
    the second claim's write finds the first one's claim and exits 5,
    before any Linear write. Its next decision sees the first claim."""
    t = int(time.time())
    j1 = make_job(jobs, "j1", phase="spec")
    j2 = make_job(jobs, "j2", phase="spec")
    F.all_jobs(store=True)
    snap = F._STORE_SNAP[F.DEFAULT_REPO]
    F.store_claim(claim(j1, ["a.py"], t))
    F._STORE_SNAP[F.DEFAULT_REPO] = snap          # the other Mac read the same state
    assert call(F.store_claim, claim(j2, ["a.py"], t)) == 5
    assert "changed" in capsys.readouterr().err
    assert set(read_doc(store)["claims"]) == {"j1"}
    seen = {d["id"]: d for d in F.all_jobs(store=True)}
    assert seen["j1"]["files"]["predicted"] == ["a.py"]          # laid over the Linear copy
    assert "files" not in F.STORE.docs["j1"]                     # never saved to Linear
    assert F.claim_of(seen["j1"])["paths"] == ["a.py"]


def test_a_renewal_between_decision_and_write_is_not_a_conflict(store, jobs):
    t = int(time.time())
    j1 = make_job(jobs, "j1", phase="spec")
    put_lease(store, "j9", "B")
    F.all_jobs(store=True)
    put_lease(store, "j9", "B")      # the holder of j9 renews: nothing the decision read changed
    F.store_claim(claim(j1, ["a.py"], t))
    assert read_doc(store)["claims"]["j1"]["predicted"] == ["a.py"]


def test_an_admission_on_a_moved_store_exits_5(store, jobs, tmp_path, monkeypatch):
    """Parallel mode on: the lease an admission takes expects the store the
    admission read. Another job's take in between is exit 5, nothing taken."""
    (tmp_path / "parallel.mode").write_text(ON + "\n")
    monkeypatch.setattr(F, "PAR_ON_READY", True)
    d = make_job(jobs, "j", phase="spec")
    F.all_jobs(store=True)
    put_lease(store, "k", "B")
    assert call(F.take_lease, d, True) == 5
    assert "j" not in read_doc(store)["leases"] and d["lease"] is None
    F.all_jobs(store=True)                       # a fresh decision
    assert call(F.take_lease, d, True) == 0
    assert read_doc(store)["leases"]["j"]["session"] == F._store_hash("A")


def test_a_store_lease_counts_as_running_for_admission(store, jobs):
    """A take whose Linear write has not landed still counts: the decision
    reads the store's live lease over Linear's empty one."""
    make_job(jobs, "k", phase="build", home="mbp")
    put_lease(store, "k", "B", host="mbp")
    plain = {d["id"]: d for d in F.all_jobs()}
    over = {d["id"]: d for d in F.all_jobs(store=True)}
    assert plain["k"]["lease"] is None
    assert over["k"]["lease"]["session"] == "store:" + F._store_hash("B")
    assert F.is_running(over["k"])


def test_the_callers_own_store_lease_is_not_laid_over(store, jobs):
    """A take of A's whose Linear write failed: A's decisions do not see the
    job as held by someone, and A's next take finds the lease its own."""
    make_job(jobs, "k", phase="build")
    put_lease(store, "k", "A")
    assert {d["id"]: d for d in F.all_jobs(store=True)}["k"]["lease"] is None
    d = F.load("k")
    assert call(F.take_lease, d) == 0 and d["lease"]["session"] == "A"


def test_files_on_parks_and_drops_the_claim(store, jobs, monkeypatch):
    """store_unclaim: a park at F files leaves no spec claim in the store."""
    t = int(time.time())
    j1 = make_job(jobs, "j1", phase="spec")
    F.all_jobs(store=True)
    F.store_claim(claim(j1, ["a.py"], t))
    F.store_unclaim(j1)
    assert read_doc(store)["claims"] == {}


# ---------------------------------------------------------------- F gc --

def test_gc_prunes_store_entries_no_job_needs(store, jobs, capsys):
    t = int(time.time())
    make_job(jobs, "live", phase="build")
    make_job(jobs, "parked", phase="pr-open")
    make_job(jobs, "done", phase="merged")
    put_lease(store, "live", "A")
    put_lease(store, "parked", "B")
    put_lease(store, "lapsed", "C", age=F.LEASE_STALE + 60)

    def claims(doc):
        doc["claims"].update({"live": {"claimed_at": t}, "done": {"claimed_at": t},
                              "gone": {"claimed_at": t - 3600}, "new": {"claimed_at": t + 5}})
        return doc
    with F.repo_ctx(F.DEFAULT_REPO):
        F.store_update(claims)
    before = origin_oid(store)
    assert call(F.cmd_gc, False) == 0
    out = capsys.readouterr().out
    assert "prune the lease store of nous: leases lapsed, parked; claims done, gone" in out
    assert origin_oid(store) == before        # a dry run writes nothing
    assert call(F.cmd_gc, True) == 0
    doc = read_doc(store)
    assert set(doc["leases"]) == {"live"} and set(doc["claims"]) == {"live", "new"}


# ------------------------------------------------------- F lease-store --

def test_lease_store_command_is_the_owners_and_probes_first(jobs, tmp_path, monkeypatch, capsys):
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "profile_names", lambda: [F.DEFAULT_REPO])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "A")
    assert call(F.dispatch, ["lease-store"]) == 0
    assert json.loads(capsys.readouterr().out)["lease_store"] == "off"
    assert call(F.dispatch, ["lease-store", "on"]) == 1          # a session never turns it on
    assert call(F.dispatch, ["lease-store", "maybe"]) == 2
    as_owner(monkeypatch)
    sh("git", "remote", "set-url", "origin", str(tmp_path / "gone.git"), cwd=wt)
    assert call(F.dispatch, ["lease-store", "on"]) == 5           # the probe failed: stays off
    assert not F.lease_store_on()
    sh("git", "remote", "set-url", "origin", str(tmp_path / "origin.git"), cwd=wt)
    capsys.readouterr()
    assert call(F.dispatch, ["lease-store", "on"]) == 0
    assert json.loads(capsys.readouterr().out)["probed"] == [F.DEFAULT_REPO]
    assert F.lease_store_on() and origin_oid(wt)                  # the probe created the store
    assert call(F.dispatch, ["lease-store", "off"]) == 0
    assert not F.lease_store_on()


# ------------------------------------------------------------ gh-guard --

G = load_module("gh_guard_store", BIN / "gh-guard")


@pytest.mark.parametrize("cmd,denied", [
    ("git push origin 0123abcd:refs/factory-state/store", True),
    ("git push origin :refs/factory-state/store", True),
    ("git push origin refs/factory-state/store", True),
    ("git push --force-with-lease=refs/factory-state/store: origin x:refs/factory-state/store", True),
    # Short names: git matches them against the remote's refs/factory-state/store.
    ("git push origin 0123abcd:factory-state/store", True),
    ("git push origin +0123abcd:factory-state/store", True),
    ("git push --force origin 0123abcd:factory-state/store", True),
    ("git push origin :factory-state/store", True),
    ("git push origin --delete factory-state/store", True),
    ("git push -d origin factory-state/store", True),
    ("git push origin 0123abcd:refs/factory-state", True),
    ("git push origin fix/factory-state-view", False),
    ("git push origin v1.0 refs/tags/v2", False),
    ("git push origin fix/x", False),
])
def test_gh_guard_denies_agent_pushes_to_the_lease_store(tmp_path, monkeypatch, cmd, denied):
    monkeypatch.setattr(G, "FACTORY", tmp_path)
    monkeypatch.setattr(G, "LOG", tmp_path / "gh-guard.log", raising=False)
    monkeypatch.setattr(G, "current_branch", lambda cwd: "fix/x")
    monkeypatch.setattr(G, "remote_slug", lambda remote, cwd: None, raising=False)
    why = G.verdict(cmd, "/repo")
    assert (why is not None) == denied, why
    if denied:
        assert "lease store" in str(why)
