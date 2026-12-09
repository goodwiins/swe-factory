"""GOO-803: the owner abandons an active job whose home Mac is off.

`F set <job> phase=abandoned` from the owner's own terminal on another Mac
closes the job once no live session drives it on its home Mac. Only the
shared document changes (abandoned_by/on/home, finished); home stays, so the
home Mac's gc cleans its own files when it comes back.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q test_abandon_remote.py
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from test_factory import F, as_host, as_owner, call, git_repo, jobs, make_job, sh, stub_git  # noqa: F401

J = "2026-11-24-daily-brief-start-needs-a-separate"


def lapsed(host: str = "mbp", session: str = "S-mbp") -> dict:
    old = time.time() - F.LEASE_STALE - 600
    return {"session": session, "host": host, "since": old, "beat": old, "expires": old}


def live(host: str = "mbp", session: str = "S-mbp") -> dict:
    t = time.time()
    return {"session": session, "host": host, "since": t, "beat": t, "expires": t + F.LEASE_STALE}


def remote_job(jobs: Path, lease: dict | None, **kw) -> dict:
    """GOO-803's job as the mini sees it: approve, round 3, home mbp."""
    return make_job(jobs, J, phase="approve", round=3, home="mbp", linear="GOO-803",
                    lease=lease, **kw)


def not_a_tty(monkeypatch):
    class NoTTY:
        def isatty(self):
            return False
    monkeypatch.setattr(F.sys, "stdin", NoTTY())


@pytest.mark.parametrize("lease", ["lapsed", "free"])
def test_owner_abandons_a_remote_job_whose_lease_is_not_live(jobs, monkeypatch, capsys, lease):
    remote_job(jobs, lapsed() if lease == "lapsed" else None)
    as_owner(monkeypatch)
    assert F.lease_state(F.load(J)) == "remote"
    capsys.readouterr()
    assert call(F.cmd_set, J, ["phase=abandoned"]) == 0
    out = capsys.readouterr()
    doc = F.STORE.docs[J]
    assert doc["phase"] == "abandoned" and doc["home"] == "mbp"  # home unchanged
    assert (doc["abandoned_by"], doc["abandoned_on"], doc["abandoned_home"]) == ("owner", "mini", "mbp")
    assert doc["finished"] and doc["lease"] is None and doc["round"] == 3
    assert json.loads(out.out)["phase"] == "abandoned"  # stdout stays the job's JSON
    assert "not deleted" in out.err and f"mbp's branch factory/{J}" in out.err
    # Nothing but the shared document: no Linear documents written from here.
    assert getattr(F.STORE, "doc_calls", 0) == 0


def test_owner_abandon_takes_an_optional_note(jobs, monkeypatch):
    remote_job(jobs, lapsed())
    as_owner(monkeypatch)
    assert call(F.cmd_set, J, ["phase=abandoned", "note=mbp off; branch never pushed"]) == 0
    assert F.STORE.docs[J]["note"] == "mbp off; branch never pushed"


def test_owner_refused_while_the_remote_lease_is_live(jobs, monkeypatch, capsys):
    remote_job(jobs, live())
    as_owner(monkeypatch)
    rev = F.STORE.docs[J]["rev"]
    assert call(F.cmd_set, J, ["phase=abandoned"]) == 3
    err = capsys.readouterr().err
    assert "leased by a live session on mbp" in err and "abandon it there" in err
    doc = F.STORE.docs[J]
    assert doc["phase"] == "approve" and doc["rev"] == rev and "abandoned_on" not in doc
    assert doc["lease"]["session"] == "S-mbp"


@pytest.mark.parametrize("who", ["session", "anon-session", "no-terminal"])
def test_a_session_gets_the_existing_refusal(jobs, monkeypatch, capsys, who):
    remote_job(jobs, lapsed())
    if who == "session":
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "S-mini")
        as_owner_tty = True
    elif who == "anon-session":
        monkeypatch.setenv("CLAUDECODE", "1")  # no session id: a synthetic one
        as_owner_tty = True
    else:
        as_owner_tty = False
    if as_owner_tty:
        monkeypatch.setattr(F.sys, "stdin", type("T", (), {"isatty": lambda self: True})())
    else:
        not_a_tty(monkeypatch)
    assert not F.is_owner(["test-owner"])
    rev = F.STORE.docs[J]["rev"]
    assert call(F.cmd_set, J, ["phase=abandoned"]) == 3
    assert f"job {J} lives on mbp; drive it there. Only the owner moves a job between Macs" \
        in capsys.readouterr().err
    doc = F.STORE.docs[J]
    assert doc["phase"] == "approve" and doc["rev"] == rev and "abandoned_on" not in doc


def test_init_for_the_same_issue_works_after_the_abandon(jobs, tmp_path, monkeypatch, capsys):
    stub_git(monkeypatch, {"rev-parse": "b" * 40})
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    remote_job(jobs, lapsed())
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "S-mini")
    assert call(F.cmd_init, ["daily", "brief", "start", "--linear", "GOO-803"]) == 3  # one issue, one job
    assert "already has factory job" in capsys.readouterr().err
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    as_owner(monkeypatch)
    assert call(F.cmd_set, J, ["phase=abandoned"]) == 0
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "S-mini")
    capsys.readouterr()
    assert call(F.cmd_init, ["daily", "brief", "start", "--linear", "GOO-803"]) == 0
    new = json.loads(capsys.readouterr().out)
    assert new["linear"] == "GOO-803" and new["phase"] == "spec" and new["home"] == "mini"
    assert new["id"] != J and F.STORE.docs[J]["phase"] == "abandoned"
    assert F.init_rival(F.load(new["id"])) is None


@pytest.mark.parametrize("dirty", [False, True])
def test_the_home_mac_comes_back_and_cleans_its_own_files(jobs, tmp_path, monkeypatch, capsys, dirty):
    """The mbp kept the worktree, an unpushed commit on factory/<id> and a
    session whose lease lapsed. After the owner abandoned the job on the
    mini, nothing on the mbp resurrects it, its lease code does not fail, and
    its gc removes a clean worktree but keeps the branch with the commit."""
    repo = git_repo(tmp_path)
    sh("git", "checkout", "-q", "develop", cwd=repo)
    wts = tmp_path / "wts"
    wt = wts / f"factory-{J}"
    sh("git", "worktree", "add", "-q", "-b", f"factory/{J}", str(wt), "develop", cwd=repo)
    (wt / "brief.py").write_text("x = 1\n")
    sh("git", "add", "brief.py", cwd=wt)
    sh("git", "commit", "-qm", "unpushed work", cwd=wt)
    unpushed = sh("git", "rev-parse", "HEAD", cwd=wt)
    if dirty:
        (wt / "scratch.txt").write_text("not committed\n")
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setattr(F, "WORKTREES", wts)

    # The mbp, before it went off: the job and its worktree live there.
    as_host(monkeypatch, tmp_path, "mbp")
    remote_job(F.JOBS, lapsed(), worktree=str(wt))
    assert F.load(J)["worktree"] == str(wt)

    # The mini: the owner abandons it.
    as_host(monkeypatch, tmp_path, "mini")
    as_owner(monkeypatch)
    assert call(F.cmd_set, J, ["phase=abandoned"]) == 0
    assert wt.is_dir() and sh("git", "rev-parse", f"factory/{J}", cwd=repo) == unpushed

    # The mbp is back; its old session runs its next commands.
    as_host(monkeypatch, tmp_path, "mbp")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "S-mbp")
    assert not F.is_owner(["test-owner"])
    capsys.readouterr()
    assert call(F.cmd_active) == 1 and json.loads(capsys.readouterr().out) == {"next": "none"}
    assert call(F.cmd_claim, J) == 1
    assert call(F.cmd_set, J, ["phase=approve"]) == 1
    assert call(F.cmd_set, J, ["phase=pushed"]) == 1
    assert call(F.cmd_commit, J, []) == 1
    note = tmp_path / "n.md"
    note.write_text("back")
    assert call(F.cmd_reopen, J, ["--to", "build", "--note", str(note)]) == 1
    assert call(F.cmd_release, J) == 0
    d = F.load(J)
    assert d["phase"] == "abandoned" and d["lease"] is None and d["home"] == "mbp"

    capsys.readouterr()
    assert call(F.cmd_gc, True) == 0
    gc_out = capsys.readouterr().out
    if dirty:
        assert wt.is_dir() and f"keep worktree factory-{J}" in gc_out
    else:
        assert not wt.exists() and f"remove worktree factory-{J}" in gc_out
    # The branch and its unpushed commit stay on the mbp.
    assert sh("git", "rev-parse", f"factory/{J}", cwd=repo) == unpushed
    doc = F.STORE.docs[J]
    assert doc["phase"] == "abandoned" and doc["home"] == "mbp" and doc["abandoned_on"] == "mini"


def test_a_local_home_job_behaves_as_before(jobs, monkeypatch, capsys):
    """On the job's own Mac nothing changes: the owner is never refused by a
    lease, a session abandons the job it holds, and no remote-abandon fields
    or notice appear."""
    make_job(jobs, "own", phase="approve", round=3, home="mini", lease=live("mini", "A"))
    as_owner(monkeypatch)
    capsys.readouterr()
    assert call(F.cmd_set, "own", ["phase=abandoned"]) == 0
    out = capsys.readouterr()
    doc = F.STORE.docs["own"]
    assert doc["phase"] == "abandoned" and out.err == ""
    assert not {"abandoned_by", "abandoned_on", "abandoned_home", "finished"} & set(doc)

    make_job(jobs, "sess", phase="build", home="mini", lease=None)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "A")
    assert call(F.cmd_set, "sess", ["phase=abandoned"]) == 0
    doc = F.STORE.docs["sess"]
    assert doc["phase"] == "abandoned" and "abandoned_on" not in doc

    # Another live session's lease still stops a session, as before.
    make_job(jobs, "held", phase="build", home="mini", lease=live("mini", "B"))
    assert call(F.cmd_set, "held", ["phase=abandoned"]) == 3
    assert F.STORE.docs["held"]["phase"] == "build"


def test_owner_still_sets_other_fields_on_a_remote_job_as_before(jobs, monkeypatch, capsys):
    """Only phase=abandoned takes the new path: other owner sets on a remote
    job (here a live lease) go through unchanged, with no notice."""
    remote_job(jobs, live())
    as_owner(monkeypatch)
    capsys.readouterr()
    assert call(F.cmd_set, J, ["hold=wait for the mbp"]) == 0
    assert capsys.readouterr().err == ""
    doc = F.STORE.docs[J]
    assert doc["phase"] == "approve" and doc["hold"] == "wait for the mbp" and "abandoned_on" not in doc
