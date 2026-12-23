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
        doc["leases"][job] = {"session": F._store_who(session, host),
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
    assert lease["session"] == F._store_who(winner)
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
    assert read_doc(store)["leases"]["j"]["session"] == F._store_who("A")
    monkeypatch.setattr(F, "_store_push", real_push)
    put_lease(store, "j", "A", age=F.LEASE_STALE + 60)   # lapsed again: B takes it over
    assert call(F.take_lease, d) == 0
    assert read_doc(store)["leases"]["j"]["session"] == F._store_who("B")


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
    return {"session": F._store_who("B"), "since": t, "beat": t,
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
    assert read_doc(store)["leases"]["j"]["session"] == F._store_who("B")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "B")
    assert call(F.dispatch, ["release", "j"]) == 0
    assert "j" not in read_doc(store)["leases"]


def test_the_owner_releases_any_store_lease(store, jobs, monkeypatch):
    make_job(jobs, "j")
    put_lease(store, "j", "B")
    as_owner(monkeypatch)
    # GOO-907: a lease only the store holds (Linear shows none) is not
    # free: a terminal clears it only once the OS authenticates the owner.
    asked = []
    monkeypatch.setattr(F, "_owner_authenticate", lambda request: asked.append(request) or False)
    assert call(F.dispatch, ["release", "j"]) == 1 and "j" in read_doc(store)["leases"]
    monkeypatch.setattr(F, "_owner_authenticate", lambda request: asked.append(request) or True)
    assert call(F.dispatch, ["release", "j"]) == 0
    assert "j" not in read_doc(store)["leases"] and len(asked) == 2
    assert call(F.dispatch, ["release", "j"]) == 0 and len(asked) == 2   # free now: no prompt


def test_a_terminal_release_with_an_unreadable_store_key_exits_5(store, jobs, tmp_path, monkeypatch):
    """GOO-907: whether a terminal's release clears another lease is read
    from the store with this Mac's key; a key that cannot be read exits 5,
    as a release that reads it always did, before any prompt."""
    make_job(jobs, "j")
    put_lease(store, "j", "B", handoff="0" * 24)   # a hand-off: its check reads the key
    (tmp_path / "lease-store.key").write_text("not a key\n")
    monkeypatch.setattr(F, "_STORE_KEYS", {})
    as_owner(monkeypatch)
    asked = []
    monkeypatch.setattr(F, "_owner_authenticate", lambda request: asked.append(request) or True)
    assert call(F.dispatch, ["release", "j"]) == 5 and asked == []
    assert "j" in read_doc(store)["leases"]


def test_handoff_goes_through_the_store_to_the_next_claim(store, jobs, monkeypatch):
    make_job(jobs, "j")
    assert call(F.dispatch, ["claim", "j"]) == 0
    assert call(F.dispatch, ["handoff", "j"]) == 0
    lease = read_doc(store)["leases"]["j"]
    assert lease["handoff"] == F._store_token("j") and lease["session"] is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "C")
    assert call(F.dispatch, ["claim", "j"]) == 0
    assert read_doc(store)["leases"]["j"]["session"] == F._store_who("C")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "D")
    assert call(F.dispatch, ["claim", "j"]) == 3


def test_the_store_holds_keyed_hashes_not_session_ids_or_host_names(store, jobs, tmp_path):
    import hashlib
    d = make_job(jobs, "j")
    F.take_lease(d)
    with F.repo_ctx(F.DEFAULT_REPO):
        oid = F.store_read()[0]
    raw = sh("git", "cat-file", "blob", f"{oid}:store.json", cwd=store)
    entry = json.loads(raw)["leases"]["j"]
    assert set(entry) == {"session", "since", "beat", "expires"}       # no host
    assert '"A"' not in raw and "mini" not in raw and entry["session"] == F._store_who("A")
    # A plain hash of the session or the host does not give it: the key is
    # this Mac's secret, made on first use, readable by its owner only.
    for guess in ("A", "mini", "session\0mini\0A", "factory-lease\0A"):
        assert hashlib.sha256(guess.encode()).hexdigest()[:24] != entry["session"]
    key = tmp_path / "lease-store.key"
    assert key.stat().st_mode & 0o077 == 0 and len(key.read_text().strip()) == 64
    assert F._store_who("A") != F._store_who("A", "mbp")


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
    assert read_doc(store)["leases"]["j"]["session"] == F._store_who("A")


def test_a_store_lease_counts_as_running_for_admission(store, jobs):
    """A take whose Linear write has not landed still counts: the decision
    reads the store's live lease over Linear's empty one."""
    make_job(jobs, "k", phase="build", home="mbp")
    put_lease(store, "k", "B", host="mbp")
    plain = {d["id"]: d for d in F.all_jobs()}
    over = {d["id"]: d for d in F.all_jobs(store=True)}
    assert plain["k"]["lease"] is None
    assert over["k"]["lease"]["session"] == "store:" + F._store_who("B", "mbp")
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
    put_lease(store, "parked", "B", age=700)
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
    # GOO-872 (finding 8): a push is judged against the repo's factory
    # branches first; "/repo" is no repository, so stand in a repo with none.
    monkeypatch.setattr(G, "factory_leaks", lambda cur, branches: {})
    why = G.verdict(cmd, "/repo")
    assert (why is not None) == denied, why
    if denied:
        assert "lease store" in str(why)


# ------------------------------------------------- review fixes (#54) --

def linear_down(monkeypatch) -> None:
    """Linear refuses every write from now on (reads still work)."""
    def fail(doc):
        raise F.StoreError("Linear unreachable: test")
    monkeypatch.setattr(F.STORE, "write", fail)


@pytest.mark.parametrize("then", ["handoff", "release", "renew"])
def test_a_handoff_whose_linear_save_failed_locks_nobody_out(store, jobs, monkeypatch, then):
    """F handoff wrote the store's hand-off, then Linear refused (exit 4):
    Linear still shows this session's lease. Its retry, its release and its
    renewal all go through; the hand-off token is this Mac's, no host name."""
    make_job(jobs, "j")
    assert call(F.dispatch, ["claim", "j"]) == 0
    real = F.STORE.write
    linear_down(monkeypatch)
    assert call(F.dispatch, ["handoff", "j"]) == 4
    assert read_doc(store)["leases"]["j"] == {**read_doc(store)["leases"]["j"], "session": None,
                                              "handoff": F._store_token("j")}
    assert F.STORE.docs["j"]["lease"]["session"] == "A"
    monkeypatch.setattr(F.STORE, "write", real)
    if then == "handoff":
        assert call(F.dispatch, ["handoff", "j"]) == 0
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "C")
        assert call(F.dispatch, ["claim", "j"]) == 0           # the job's own session takes it
        assert read_doc(store)["leases"]["j"]["session"] == F._store_who("C")
    elif then == "release":
        assert call(F.dispatch, ["release", "j"]) == 0
        assert "j" not in read_doc(store)["leases"]
    else:
        d = F.load("j")
        d["lease"]["store"]["at"] -= F.STORE_RENEW_S            # due for a store write
        assert call(F.take_lease, d) == 0
        assert read_doc(store)["leases"]["j"]["session"] == F._store_who("A")


def test_another_macs_handoff_is_not_taken_by_a_session_here(store, jobs, monkeypatch):
    """The token is per Mac: a hand-off written on another Mac is another
    session's live lease here, whatever Linear says."""
    make_job(jobs, "j")
    with F.repo_ctx(F.DEFAULT_REPO):
        F._store_push(None, {"v": 1, "claims": {}, "leases": {"j": {
            "session": None, "since": int(time.time()), "beat": int(time.time()),
            "expires": int(time.time()) + 600, "handoff": "0" * 24}}})
    assert call(F.dispatch, ["claim", "j"]) == 3


def test_a_take_whose_linear_save_fails_is_dropped_from_the_store(store, jobs, monkeypatch, capsys):
    """F claim wrote the store lease, then Linear refused the save (exit 4):
    as the process ends, run() drops that lease, so the store does not hold
    a job Linear shows free until it lapses."""
    make_job(jobs, "j")
    linear_down(monkeypatch)
    seen = []
    real = F.store_release_pending

    def spy():
        seen.append(dict(read_doc(store)["leases"]))
        real()
    monkeypatch.setattr(F, "store_release_pending", spy)
    monkeypatch.setattr(F.sys, "argv", ["factory", "claim", "j"])
    assert call(F.run) == 4
    assert seen and seen[0]["j"]["session"] == F._store_who("A")   # written before Linear
    assert "j" not in read_doc(store)["leases"]                    # and dropped at the end
    assert "never reached Linear" in capsys.readouterr().err
    assert F._STORE_PENDING == {}


def test_a_take_that_reached_linear_and_a_renewal_are_never_dropped(store, jobs, monkeypatch):
    make_job(jobs, "j")
    monkeypatch.setattr(F.sys, "argv", ["factory", "claim", "j"])
    assert call(F.run) == 0
    assert read_doc(store)["leases"]["j"]["session"] == F._store_who("A")
    d = F.load("j")
    d["lease"]["store"]["at"] -= F.STORE_RENEW_S
    F.take_lease(d)                         # a renewal written to the store, then Linear fails
    assert F._STORE_PENDING == {}           # Linear still shows the lease: the store keeps it
    F.store_release_pending()
    assert "j" in read_doc(store)["leases"]


def test_store_leases_linear_shows_not_active_or_not_at_all_count_as_running(store, jobs, monkeypatch):
    """F wake writes the store while Linear still shows the job blocked; F
    init writes it before Linear knows the job. Another Mac's admission
    counts both against PAR_GLOBAL_MAX; neither is driven or homed here."""
    make_job(jobs, "w", phase="blocked", waits_on=["x"], home="mbp")
    make_job(jobs, "h", phase="build", lease={"session": "Z", "host": "mini", "since": int(time.time()),
                                             "beat": int(time.time()), "expires": int(time.time()) + 3600})
    put_lease(store, "w", "B", host="mbp")
    put_lease(store, "new-job", "B", host="mbp")
    plain = F.all_jobs()
    assert [d["id"] for d in F.running_all(plain)] == ["h"]
    jobs_ = F.all_jobs(store=True)
    assert sorted(d["id"] for d in F.running_all(jobs_)) == ["h", "new-job", "w"]
    assert [d["id"] for d in F.running_here(jobs_)] == ["h"]
    stand_in = next(d for d in jobs_ if d["id"] == "new-job")
    assert stand_in["phase"] is None and F.claim_of(stand_in) is None
    monkeypatch.setattr(F, "PAR_GLOBAL_MAX", 3)
    monkeypatch.setattr(F, "free_gb", lambda: 500.0)
    ok, why = F.admit(None, jobs_, True, 2, "A")
    assert not ok and why.startswith("global: 4 jobs")
    assert F.admit(None, plain, True, 2, "A")[1].startswith("global") is False


def test_gc_keeps_a_fresh_lease_of_a_job_linear_shows_parked_or_does_not_know(store, jobs, capsys):
    """A wake or an init between its store write and its Linear save: gc
    leaves the lease for 10 minutes after its last beat."""
    make_job(jobs, "waking", phase="blocked", waits_on=["x"])
    put_lease(store, "waking", "B")
    put_lease(store, "starting", "B")
    put_lease(store, "old", "B", age=700)
    assert call(F.cmd_gc, True) == 0
    assert set(read_doc(store)["leases"]) == {"waking", "starting"}


def test_a_lost_race_is_read_from_the_ref_not_from_gits_wording(store, jobs, monkeypatch):
    """A push refused in words no test has seen: the ref moved, so another
    write landed first; the change reads again and lands."""
    real = F._store_run
    raced = []

    def run(args, *a, **k):
        if args[0] == "push" and not raced:
            raced.append(1)
            monkeypatch.setattr(F, "_store_run", real)
            put_lease(store, "k", "B")                  # the other writer
            monkeypatch.setattr(F, "_store_run", run)
            new = args[-1].split(":")[0]
            return subprocess.CompletedProcess(args, 1, f"!\t{new}:{REF}\t[remote rejected] (some new words)\n", "")
        return real(args, *a, **k)
    monkeypatch.setattr(F, "_store_run", run)
    d = make_job(jobs, "j")
    assert call(F.take_lease, d) == 0
    assert raced and set(read_doc(store)["leases"]) == {"j", "k"}


def test_a_refused_push_on_an_unmoved_ref_is_exit_5_whatever_its_words(store, jobs, monkeypatch, capsys):
    """A push refused with words that read like a lost race (stale info)
    while the ref did not move: not a race, the store is unwritable."""
    put_lease(store, "k", "B")
    real = F._store_run

    def run(args, *a, **k):
        if args[0] == "push":
            new = args[-1].split(":")[0]
            return subprocess.CompletedProcess(args, 1, f"!\t{new}:{REF}\t[rejected] (stale info)\n", "")
        return real(args, *a, **k)
    monkeypatch.setattr(F, "_store_run", run)
    d = make_job(jobs, "j")
    pushes = count_git(monkeypatch)
    assert call(F.take_lease, d) == 5
    assert "lease store unreachable" in capsys.readouterr().err
    assert sum(c[0] == "push" for c in pushes) == 1     # read once, never retried as a race


def mode_on(tmp_path: Path, monkeypatch, text: str = ON) -> None:
    (tmp_path / "parallel.mode").write_text(text + "\n")
    monkeypatch.setattr(F, "PAR_ON_READY", True)
    monkeypatch.setattr(F, "free_gb", lambda: 50.0)
    monkeypatch.setattr(F, "par_mem", lambda: {"free_pct": 40, "swap_used_mb": 0, "swap_total_mb": 0})


def lease_of(sid: str) -> dict:
    t = int(time.time())
    return {"session": sid, "host": "mini", "since": t, "beat": t, "expires": t + 3600}


SPEC = "# T\n\n## Acceptance criteria\n1. It works.\n\n## Files\n- `README`\n"


def spec_job(jobs: Path, wt: Path, jid: str = "j") -> None:
    make_job(jobs, jid, phase="spec", base_sha=sh("git", "rev-parse", "develop", cwd=wt), lease=lease_of("A"))
    (jobs / jid / "spec.md").write_text(SPEC)


def holder_k(jobs: Path, wt: Path, store_paths: list[str]) -> None:
    """Job k runs (Linear lease of Z); Linear has its old claim on other.py,
    the store a newer one."""
    files = {"spec_sha": "s" * 40, "predicted": ["other.py"], "implied": [], "single": [], "wide": [],
             "ui": False, "exclusive": False, "claimed_at": 1_700_000_000}
    make_job(jobs, "k", phase="build", files=files, lease=lease_of("Z"))
    with F.repo_ctx(F.DEFAULT_REPO):
        F.store_update(lambda doc: {**doc, "claims": {"k": {**files, "predicted": store_paths,
                                                            "claimed_at": int(time.time())}}})


def test_files_in_mode_on_reads_the_store_and_parks_on_a_claim_only_the_store_has(
        store, jobs, tmp_path, monkeypatch, capsys):
    """The real F files (_files_on): k's newer claim on README lives only in
    the store. F files relates j to it (hard), parks j, and leaves neither a
    claim nor a lease of j in the store."""
    mode_on(tmp_path, monkeypatch)
    spec_job(jobs, store)
    holder_k(jobs, store, ["README"])
    assert call(F.cmd_files, "j") == 1                       # parked
    out = json.loads(capsys.readouterr().out)
    assert out["relations"] == [{"job": "k", "strength": "hard", "kind": "file", "paths": ["README"]}]
    assert F.STORE.docs["j"]["phase"] == "blocked"
    doc = read_doc(store)
    assert "j" not in doc["claims"] and "j" not in doc["leases"]


def test_files_in_mode_on_writes_the_claim_to_the_store_then_linear(store, jobs, tmp_path, monkeypatch, capsys):
    mode_on(tmp_path, monkeypatch)
    spec_job(jobs, store)
    holder_k(jobs, store, ["elsewhere.py"])
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    sc = read_doc(store)["claims"]["j"]
    assert sc["predicted"] == ["README"] and sc["claimed_at"] == out["claimed_at"]
    assert F.STORE.docs["j"]["files"]["claimed_at"] == out["claimed_at"]


def test_files_in_shadow_writes_its_claim_whatever_moved_in_the_store(store, jobs, tmp_path, monkeypatch, capsys):
    """The real shadow path (_files_claim_locked) decides nothing: another
    write between its read and its claim is no exit 5, and the claim lands
    in the store and in Linear."""
    mode_on(tmp_path, monkeypatch, "shadow")
    spec_job(jobs, store)
    real = F.par_fit

    def fit(d):
        put_lease(store, "x", "B")       # another Mac's take, after the decision's read
        return real(d)
    monkeypatch.setattr(F, "par_fit", fit)
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "shadow"
    assert read_doc(store)["claims"]["j"]["claimed_at"] == out["claimed_at"]
    assert F.STORE.docs["j"]["files"]["claimed_at"] == out["claimed_at"]


def decide(name: str, jobs: Path, wt: Path):
    """Set up job j for decision `name`; returns the call that decides."""
    if name == "claim":
        make_job(jobs, "j", phase="build")
        return lambda: F.dispatch(["claim", "j"])
    if name == "active":
        make_job(jobs, "j", phase="build", files={"spec_sha": "s" * 40, "predicted": ["a.py"], "implied": [],
                                                  "claimed_at": 1_700_000_000})
        return lambda: F.dispatch(["active"])
    if name == "wake":
        make_job(jobs, "j", phase="blocked", worktree=str(wt), branch="factory/j",
                 base_sha=sh("git", "rev-parse", "develop", cwd=wt),
                 waits_on=[{"job": "h", "kind": "file", "paths": ["a.py"]}], waiting_since=int(time.time()) - 60)
        return lambda: F.cmd_wake("j")
    return lambda: F._init_job("a request", "req", "GOO-77", False, 2)


@pytest.mark.parametrize("name", ["claim", "active", "wake", "init"])
def test_each_admission_reads_the_store_and_its_take_expects_that_read(
        store, jobs, tmp_path, monkeypatch, capsys, name):
    """F claim, F active, F wake and F init in mode on decide on
    all_jobs(store=True); another Mac's take landing between that read and
    the take is exit 5, and nothing of this command is in the store."""
    mode_on(tmp_path, monkeypatch)
    run = decide(name, jobs, store)
    reads = []
    real = F.all_jobs

    def spy(store=False):
        out = real(store=store)
        reads.append(store)
        if store and reads.count(True) == 1:
            put_lease(F.REPO, "k", "B")
        return out
    monkeypatch.setattr(F, "all_jobs", spy)
    assert call(run) == 5, capsys.readouterr().err
    assert True in reads
    assert "changed" in capsys.readouterr().err
    assert set(read_doc(store)["leases"]) == {"k"}


def test_wake_takes_the_lease_before_it_touches_the_worktree(store, jobs, tmp_path, monkeypatch, capsys):
    """A take the store refuses (another session's live store lease): exit
    3, no worktree work, the job still waiting in Linear."""
    mode_on(tmp_path, monkeypatch)
    run = decide("wake", jobs, store)
    put_lease(store, "j", "B", host="mbp")
    touched = []
    monkeypatch.setattr(F, "ensure_worktree", lambda d: touched.append(d["id"]))
    assert call(run) == 3
    assert "leased by another session in the lease store" in capsys.readouterr().err
    assert touched == [] and F.STORE.docs["j"]["phase"] == "blocked"


@pytest.fixture
def store_off(jobs, tmp_path, monkeypatch):
    """A repo with an origin, the lease store off (no lease-store file)."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "profile_names", lambda: [F.DEFAULT_REPO])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "A")
    return count_git(monkeypatch)


def test_store_off_release_handoff_and_gc_run_no_git_and_behave_as_before(store_off, jobs, monkeypatch, capsys):
    make_job(jobs, "j")
    assert call(F.dispatch, ["claim", "j"]) == 0
    assert call(F.dispatch, ["handoff", "j"]) == 0
    lease = F.STORE.docs["j"]["lease"]
    assert lease["session"] == "handoff" and lease["handoff"] is True and "store" not in lease
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "C")
    assert call(F.dispatch, ["claim", "j"]) == 0
    assert call(F.dispatch, ["release", "j"]) == 0
    assert F.STORE.docs["j"]["lease"] is None
    capsys.readouterr()
    assert call(F.cmd_gc, True) == 0
    assert "lease store" not in capsys.readouterr().out
    assert store_off == []                                   # no store git call at all
    assert not (Path(F.FACTORY) / "lease-store.key").exists()


def test_an_old_helpers_take_during_the_store_write_is_caught_at_the_linear_write(store, jobs, monkeypatch, capsys):
    """An older helper (no store) takes the job in Linear while this take's
    store write runs: save_shared's read right before the Linear write finds
    the new rev, exit 5, and the store lease is dropped as the process ends."""
    make_job(jobs, "j")
    real = F._store_push

    def push(expect, doc):
        out = real(expect, doc)
        old = F.STORE.docs["j"]                       # the old helper's write lands now
        F.STORE.docs["j"] = {**old, "rev": old["rev"] + 1, "lease": lease_of("Z")}
        return out
    monkeypatch.setattr(F, "_store_push", push)
    monkeypatch.setattr(F.sys, "argv", ["factory", "claim", "j"])
    assert call(F.run) == 5
    assert "changed in Linear since this command read it" in capsys.readouterr().err
    assert F.STORE.docs["j"]["lease"]["session"] == "Z"
    assert "j" not in read_doc(store)["leases"]


KEY_MAKER = """import importlib.machinery, importlib.util, pathlib, sys, time
loader = importlib.machinery.SourceFileLoader("h", sys.argv[1])
spec = importlib.util.spec_from_loader("h", loader)
F = importlib.util.module_from_spec(spec)
loader.exec_module(F)
F.FACTORY = pathlib.Path(sys.argv[2])
go = pathlib.Path(sys.argv[3])
while not go.exists():
    time.sleep(0.001)
print(F._store_key().decode())
"""


def test_the_key_is_made_once_whatever_races_to_make_it(jobs, tmp_path, monkeypatch):
    """Many threads and two processes make this Mac's key at once: every
    caller gets the one key on disk. A second key written over the first
    would turn a session's own store lease into another session's (exit 3)."""
    monkeypatch.setattr(F, "_STORE_KEYS", {})
    real_link = F.os.link

    def slow_link(src, dst, *a, **k):       # every maker has its tmp file before any link
        time.sleep(0.05)
        return real_link(src, dst, *a, **k)
    monkeypatch.setattr(F.os, "link", slow_link)
    helper = BIN / os.environ.get("FACTORY_BIN", "factory")
    go = tmp_path / "go"
    procs = [subprocess.Popen(["python3", "-c", KEY_MAKER, str(helper), str(tmp_path), str(go)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    start = threading.Barrier(16)
    keys, errors = [], []

    def make():
        start.wait()
        try:
            keys.append(F._store_key())
        except Exception as e:              # noqa: BLE001 - the test reports it
            errors.append(repr(e))
    threads = [threading.Thread(target=make) for _ in range(16)]
    go.write_text("")
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    outs = [p.communicate(timeout=60) for p in procs]
    assert errors == [] and all(p.returncode == 0 for p in procs), (errors, [e for _, e in outs])
    on_disk = (tmp_path / "lease-store.key").read_text().strip()
    assert {k.decode() for k in keys} | {o.strip() for o, _ in outs} == {on_disk}
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith("lease-store.key.")]


# Two different job ids can name one issue. Delay the first Linear write
# until a second init has tried to register its own id.
@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_issue_reserved_before_worktree_and_first_write(store, jobs, tmp_path, monkeypatch, capsys, runtime):
    mode_on(tmp_path, monkeypatch, "on 1 2026-11-30")
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "trees")
    monkeypatch.setattr(F, "session_id", lambda: runtime + "-fixture")
    original = F.STORE.write
    attempts = []

    def delayed(doc):
        if doc["rev"] == 1 and not attempts:
            attempts.append("in progress")
            with monkeypatch.context() as other:
                other.setenv("FACTORY_HOST", "mbp")
                other.setattr(F, "_STORE_SNAP", {})
                other.setattr(F, "_STORE_PENDING", {})
                other.setattr(F, "_STORE_HELD", set())
                attempts.append(call(F.cmd_init, ["second", "--linear", "GOO-77"]))
                attempts.append(sh("git", "branch", "--list", "factory/*second", cwd=store))
        original(doc)

    monkeypatch.setattr(F.STORE, "write", delayed)
    assert call(F.cmd_init, ["first", "--linear", "GOO-77", "--autonomous"]) == 0
    assert attempts == ["in progress", 3, ""]
    assert len(F.STORE.docs) == len(read_doc(store)["leases"]) == 1
    winner, = F.STORE.docs.values()
    assert winner["home"] == "mini"
    assert winner["init_id"]
    capsys.readouterr()
    monkeypatch.setenv("FACTORY_HOST", "mbp")
    assert call(F.cmd_init, ["retry", "--linear", "GOO-77"]) == 3
    reply = json.loads(capsys.readouterr().out)
    assert (reply["id"], reply["home"], reply["init_id"]) == (winner["id"], "mini", winner["init_id"])


def test_issue_crash_takeover_and_late_writer(store, monkeypatch, capsys):
    clock = F.now()
    monkeypatch.setattr(F, "now", lambda: clock)
    issue = "GOO-77"
    first = F.reserve_issue(issue, [])  # worker dies before creating a branch
    assert call(F.reserve_issue, issue, []) == 3
    reply = json.loads(capsys.readouterr().out)
    assert reply["next"] == "hold" and reply["init_id"] == first
    clock += F.ISSUE_PREPARE_SECONDS + 1
    second = F.reserve_issue(issue, [])
    assert second != first
    F.cancel_preparation(issue, first)
    assert call(F.publish_issue, issue, first) == 3
    F.publish_issue(issue, second)
    F.cancel_preparation(issue, second)
    clock += F.ISSUE_PREPARE_SECONDS * 2
    assert call(F.reserve_issue, issue, []) == 3
    stale = {"linear": issue, "phase": "abandoned", "init_id": first}
    assert call(F.reserve_issue, issue, [stale]) == 3
    assert F.reserve_issue(issue, [dict(stale, init_id=second)]) != second


def test_issue_alias_across_profiles(store, tmp_path, monkeypatch):
    monkeypatch.setattr(F.STORE, "issue_id", lambda linear: "shared-uuid")
    first = F.reserve_issue("GOO-77", [])
    other = tmp_path / "second"
    other.mkdir()
    wt = git_repo(other)
    monkeypatch.setitem(F._BUILTIN, "REPO", store)
    monkeypatch.setattr(F.CTX, "REPO_NAME", "other")
    monkeypatch.setattr(F.CTX, "REPO", wt)
    assert call(F.reserve_issue, "RENAMED-77", []) == 3
    assert F.CTX.REPO == wt and not origin_oid(wt)
    doc = read_doc(store)["issues"]
    assert list(doc.values())[0]["init_id"] == first
    assert "GOO-77" not in str(doc) and "shared-uuid" not in str(doc)


def test_issue_worktree_failure_releases_preparation(store, monkeypatch):
    git = F.git

    def fail(*args, **kwargs):
        if args[:2] == ("worktree", "add"):
            raise SystemExit(1)
        return git(*args, **kwargs)

    monkeypatch.setattr(F, "git", fail)
    assert call(F.cmd_init, ["task", "--linear", "GOO-77"]) == 1
    assert read_doc(store)["issues"] == {}


@pytest.mark.parametrize("issues", [[], {"bad": {}}, {"a"*64: {"init_id": "bad"}},
                                    {"a"*64: {"init_id": "b"*32, "prepare_until": None}}])
def test_malformed_issue_store(issues):
    assert not F._store_wellformed(dict(v=1, leases={}, claims={}, issues=issues))
