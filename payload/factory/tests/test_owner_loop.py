"""Replay ordinary owner decisions through the real collectors and a temporary store.

The combinations are stable regression cases for evals/owner_loop.py. Use only
synthetic input. Report counters, never a question, answer or identifier.
"""
import datetime as dt
import json
import os

import pytest

from test_factory import F, LINEAR_ME, as_owner, call, gh_comment, jobs, make_job  # noqa: F401
from test_owner_chat import (ASKED, ASK_Q, JOB, LATER, Q1, SID, answers, ask_entries, ask_payload,
                             chat as chat_fixture, hook, prepare_choice, prompt_payload, setup_codex_choice,
                             user_entry, write_transcript)  # noqa: F401
from test_resolve import RESOLVE, chat_record, esc, prompts  # noqa: F401


CHANNELS = ("linear", "claude", "codex")
PRIVATE = "Keep the existing checks for this job."
CORRECTION = "Limit the change to new files."


@pytest.fixture(autouse=True)
def production_ask_rule(jobs, monkeypatch):
    """The shared jobs fixture relaxes this rule for unrelated tests."""
    monkeypatch.setattr(F, "ANSWER_NEEDS_ASKED_Q", True)
    monkeypatch.setattr(F, "_GIT_COMMON", {}, raising=False)


@pytest.fixture
def chat(chat_fixture):
    d = chat_fixture["store"].docs[JOB]
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    return chat_fixture


def test_claude_answers_after_reload(chat, monkeypatch, capsys):
    """An attended command after a late plugin load needs no second session."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setattr(F, "chat_claude_pid", lambda: 855)
    assert call(F.cmd_chat_ready) == 4
    capsys.readouterr()
    assert hook(monkeypatch, capsys, prompt_payload("/swe-factory answers")) == ""
    assert call(F.cmd_chat_ready) == 0
    assert F.epoch(json.loads(capsys.readouterr().out)["asked_since"])
    assert not chat["store"].posted and not (chat["jobs"] / JOB / "answers.md").exists()
    monkeypatch.setattr(F, "chat_claude_pid", lambda: 856)
    assert call(F.cmd_chat_ready) == 4


def reply(root, ident, body, at):
    return dict(id=ident, parentId=root["id"], body=body, user=LINEAR_ME, createdAt=at)


def git_tip(sha, args):
    common = "/synthetic/repo.git"
    if "--git-common-dir" in args:
        if "--symbolic-full-name" not in args:
            return common
        return f"true\n{sha}\n{common}\nrefs/heads/factory/{JOB}"
    return f"true\n{sha}\nrefs/heads/factory/{JOB}" if "--symbolic-full-name" in args else sha


def submit(chat, monkeypatch, capsys, channel, *, interrupted=False, cancel=False, stage="spec"):
    """One owner interaction. Leave the receiving worker in a fresh session."""
    store = chat["store"]
    store.docs[JOB].setdefault("asked_q", F.chat_qhash(F.chat_question({"id": JOB})))
    if stage:
        store.docs[JOB].update(round=0, escalated_stage=stage)
    monkeypatch.setattr(F, "git", lambda cmd, *a, **kw: (
        git_tip(store.docs[JOB].get("pushed_head", ""), a) if cmd == "rev-parse" else ""))
    monkeypatch.setattr(F, "gh", lambda *a, **kw: pytest.fail("unexpected GitHub call"))
    monkeypatch.setattr(F, "session_id", lambda: "de00a013-02e8-43e6-9b72-f22deacb263b")

    def offline(doc):
        raise F.StoreError("delivery interrupted")

    with monkeypatch.context() as m:
        if interrupted:
            m.setattr(store, "write", offline)
        if channel == "codex":
            setup_codex_choice(chat, m, options=False)
            result = F.codex_choice(JOB, SID, lambda form: ({"action": "cancel"} if cancel else
                                    {"action": "accept", "content": {"custom": PRIVATE}}))
            assert result["status"] == ("cancelled" if cancel else "pending" if interrupted else "saved")
            assert PRIVATE not in json.dumps(result)
        else:
            if channel == "claude":
                prepare_choice(chat, m, capsys)
                result = {"questions": [ASK_Q], "answers": {} if cancel else {Q1: PRIVATE}}
                write_transcript(chat["tp"], ask_entries(ASK_Q, result))
            else:
                F.post_question(F.load(JOB))
                root, = store.notes["GOO-1"]
                root["createdAt"] = ASKED
                if not cancel:
                    store.notes["GOO-1"].append(reply(root, "first", PRIVATE, LATER))
            assert call(F.cmd_answers, JOB) == (1 if cancel else 4 if interrupted else 0)
    capsys.readouterr()
    rows = store.notes["GOO-1"]
    rows[0]["createdAt"] = ASKED
    return rows


def digest(chat, monkeypatch, capsys):
    """A digest is feedback only. No writes, remote comment reads or echo."""
    store = chat["store"]
    before = json.dumps([store.docs, store.tags, store.notes])
    capsys.readouterr()
    with monkeypatch.context() as m:
        m.setattr(F, "READ_ONLY", True)
        m.setattr(store, "comments", lambda *a: pytest.fail("digest polled comments"))
        assert call(F.cmd_waiting) == 0
    text = capsys.readouterr().out
    assert PRIVATE not in text and CORRECTION not in text
    assert before == json.dumps([store.docs, store.tags, store.notes])
    return text


@pytest.mark.parametrize("case", ["claude", "codex", "edited", "other", "wrong-issue", "wrong-site", "moved", "held"])
def test_owner_handoff(chat, monkeypatch, capsys, case):
    """A parked builder needs one actionable handoff, without a second prompt or save."""
    store = chat["store"]
    doc = store.docs[JOB]
    (chat["jobs"] / JOB / "decision.md").write_text(
        "ESCALATE\nKIND: DEFECT\n\n## For the human\nRetry the unchanged checks?\n")
    doc.update(kind="DEFECT", round=1, escalated_stage="build", asked_q=F.chat_qhash(F.chat_question(doc)))
    root = F.post_question(F.load(JOB))
    monkeypatch.setattr(F, "session_id", lambda: "codex-" + SID if case == "codex" else SID)
    if case == "held":
        doc["hold"] = True
    url = "https://linear.app/example/issue/GOO-1/failed-check"
    if case == "wrong-issue":
        url = url.replace("GOO-1", "GOO-10")
    if case == "wrong-site":
        url = url.replace("linear.app", "example.org")
    row, = store.notes["GOO-1"]
    node = dict(row, user={"id": "another" if case == "other" else LINEAR_ME},
                editedAt=LATER if case == "edited" else None, createdAt=ASKED)
    linear = F.LinearStore()

    nodes = [node]

    def query(q, variables):
        assert variables == {"i": "GOO-1", "a": None}
        if case == "moved":
            doc["rev"] += 1
        return {"issue": {"url": url if "url" in q else None,
                          "comments": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}}

    monkeypatch.setattr(linear, "gql", query)
    monkeypatch.setattr(store, "comments", linear.comments)
    for _ in range(2):
        code, result = answers(capsys)
        if case in ("claude", "codex"):
            assert code == 1 and result["answers"] == [] and result["file"] is None
            assert result.get("status") == "waiting_for_owner"
            assert result.get("reply_url") == f"{url}#comment-{root}"
        else:
            assert code == (5 if case == "moved" else 1) and "reply_url" not in result
        assert len(store.notes["GOO-1"]) == 1 and not doc.get("answered")
        assert not (chat["jobs"] / JOB / "answers.md").exists()
        assert case == "moved" or doc["rev"] == 0

    if case in ("claude", "codex"):
        # The same Linear root may remain visible after a worker moves on.
        with monkeypatch.context() as m:
            m.setitem(doc, "phase", "build")
            code, result = answers(capsys)
            assert code == 1 and "reply_url" not in result and "status" not in result
        nodes.append(dict(reply(row, "one", "retry", LATER), user={"id": LINEAR_ME}))
        for _ in range(2):
            code, result = answers(capsys)
            assert code == 0 and result["status"] == "saved" and "reply_url" not in result
            assert store.docs[JOB]["rev"] == 1 and store.docs[JOB]["answered"]["thread"] == root
        assert (chat["jobs"] / JOB / "answers.md").read_text().count("retry") == 1


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("case", ["edited", "substituted", "stale", "missing", "legacy", "link", "original"])
def test_saved_answer(chat, monkeypatch, capsys, channel, case):
    """A resumed worker and a later approver independently check the saved bytes."""
    rows = submit(chat, monkeypatch, capsys, channel)
    assert call(F.cmd_reopen, JOB, []) == 0
    folder = chat["jobs"] / JOB
    saved = folder / "answers-1.md"
    original = saved.read_bytes()
    if case == "edited":
        saved.write_bytes(original + b" Changed.")
    elif case == "substituted":
        saved.write_text("## The owner answered\n\n" + CORRECTION)
    elif case == "stale":
        (folder / "answers-2.md").write_bytes(original)
    elif case == "missing":
        saved.unlink()
    elif case == "legacy":
        chat["store"].docs[JOB]["reopens"][0].pop("answer_sha", None)
    elif case == "link":
        saved.unlink()
        saved.symlink_to(folder / "answers.md")

    monkeypatch.setattr(F, "changed_files", lambda *a, **kw: [])
    before = F.load(JOB)
    for _ in range(2):
        problems = F.approval_problems(F.load(JOB), "a" * 40, "APPROVE\nHEAD: " + "a" * 40)
        assert any("saved owner answer" in item for item in problems) == (case != "original")
        assert call(F.cmd_claim, JOB) == (0 if case == "original" else 1)
        if case != "original":
            assert F.load(JOB) == before
    assert len([r for r in rows if r["body"].startswith("Factory resumed")]) == 1


@pytest.mark.parametrize("channel", CHANNELS)
def test_mismatched_record(chat, monkeypatch, capsys, channel):
    """A matching file and saved receipt cannot contradict the recorded ask."""
    submit(chat, monkeypatch, capsys, channel)
    chat["store"].docs[JOB]["asked_q"] = F.chat_qhash("Which checks should run?")
    before = F.load(JOB)
    assert F.question_changed(before) and not F.current_answer(before)
    assert call(F.cmd_reopen, JOB, []) == 1
    assert F.load(JOB) == before and not chat["store"].removed


@pytest.mark.parametrize("state", ["changed", "unrecorded"])
def test_conflicting_refresh(chat, capsys, state):
    """The previous ordinary kind cannot be used to post a different kind."""
    shared = chat["store"].docs[JOB]
    if state == "unrecorded":
        shared.pop("asked_q")
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text("ESCALATE\nKIND: SENSITIVE\n\n## For the human\nWhich checks should run?\n")
    code, report = answers(capsys)
    assert code == 1 and "Restore" in report["reply_problem"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 1
    assert not chat["store"].notes and chat["store"].docs[JOB]["rev"] == 0


@pytest.mark.parametrize("state", ["resolving", "rewrite", "held", "away", "sensitive"])
def test_parked_refresh(chat, monkeypatch, capsys, state):
    """A worker cannot replace a protected question by re-running escalation."""
    d = chat["store"].docs[JOB]
    path = chat["jobs"] / JOB / "decision.md"
    if state == "held":
        d["hold"] = "paused"
    elif state == "away":
        d["home"] = "other-mac"
    else:
        d["resolve"] = {"escalated_at": ASKED}
    if state == "sensitive":
        d["kind"] = "SENSITIVE"
        path.write_text(path.read_text().replace("KIND: POLICY", "KIND: SENSITIVE"))
    if state == "rewrite":
        path.write_text(path.read_text().replace("May CI skip", "Should CI run"))
    else:
        d.pop("asked_q")
    before = F.load(JOB)
    assert call(F.cmd_escalate, JOB, d["kind"]) == 1
    assert F.load(JOB) == before and not chat["store"].notes
    if F.resolving(before):
        assert F.resolving(F.load(JOB)) and "terminal" in capsys.readouterr().err


@pytest.mark.parametrize("state", ["resume", "decline", "changed", "missing", "retry", "handoff"])
def test_interrupted_upgrade(esc, jobs, monkeypatch, capsys, state):
    """An interrupted pre-upgrade waiver needs a new ask in the owner's terminal."""
    d = esc.docs["j"]
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    asked = prompts(monkeypatch)
    esc.failing.add("post_comment")
    cmd = ["resolve", "j", *RESOLVE]
    assert call(F.dispatch, cmd) == 4
    esc.failing.clear()
    esc.docs["j"].pop("asked_q")
    before = F.load("j")
    assert F.resolving(before)
    esc.events.clear()
    asked.clear()
    capsys.readouterr()
    result = F.collect_answers(before)
    assert not result["answers"] and "terminal" in result["reply_problem"]
    esc.notes["GOO-1"] = [dict(id="old", body="Owner: " + PRIVATE, user=LINEAR_ME, createdAt=LATER)]
    path = jobs / "j" / "decision.md"
    question = F.chat_question(before)

    def confirm(lines):
        asked.append(lines)
        if state == "changed":
            path.write_text(path.read_text().replace("Ship the head", "Change the head"))
        return state != "decline"

    monkeypatch.setattr(F, "_owner_authenticate", confirm)
    if state == "missing":
        path.unlink()
    if state in ("retry", "handoff"):
        esc.failing.add("post_comment")
        assert call(F.dispatch, cmd) == 4
        again = F.load("j")
        assert F.resolving(again) and again["asked_q"] == F.chat_qhash(question)
        assert again["escalated_at"] != before["escalated_at"] and not esc.posted
        assert not F.missing_question(again, [])
        assert call(F.cmd_escalate, "j", "POLICY") == 1
        assert F.load("j") == again
        esc.failing.clear()
    if state == "handoff":
        # The re-ask happened in the terminal. There is no public root
        # under which to mirror a pending legacy handoff.
        chat_record(monkeypatch)
    if state in ("resume", "retry", "handoff"):
        assert call(F.dispatch, cmd) == 0
        assert F.load("j")["phase"] == "approve" and len(esc.posted) == (2 if state == "handoff" else 1)
        assert esc.events[-3:] == ["answers", "reopen", "label"]
        assert PRIVATE not in (jobs / "j" / "answers-1.md").read_text()
    else:
        assert call(F.dispatch, cmd) == 1
        assert not esc.events and F.load("j") == before
    if state == "missing":
        assert not asked and "Restore" in capsys.readouterr().err
    else:
        assert len(asked) == (2 if state in ("retry", "handoff") else 1) and question in " ".join(asked[0])


@pytest.mark.parametrize("state", ["changed", "missing", "interrupted", "during", "auth"])
def test_resolve_question(esc, jobs, monkeypatch, capsys, state):
    """A known refusal should precede owner auth, waivers and the approval post."""
    d = esc.docs["j"]
    path = jobs / "j" / "decision.md"
    original = path.read_bytes()
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    asked = prompts(monkeypatch)
    if state == "missing":
        path.unlink()
    elif state == "auth":
        def change(lines):
            asked.append(lines)
            path.write_bytes(original.replace(b"Ship the head", b"Change the head"))
            return True

        monkeypatch.setattr(F, "_owner_authenticate", change)
    elif state == "during":
        # A change after preflight must still reach the terminal on stderr.
        post = esc.post_comment

        def interrupt(*args, **kwargs):
            path.unlink()
            return post(*args, **kwargs)

        monkeypatch.setattr(esc, "post_comment", interrupt)
    else:
        path.write_bytes(original.replace(b"Ship the head", b"Change the head"))
        if state == "interrupted":
            d["resolve"] = {"escalated_at": d["escalated_at"]}
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 1
    if state == "during":
        assert len(asked) == 1 and esc.events == ["waive", "comment"]
    elif state == "auth":
        assert len(asked) == 1 and not esc.events and not esc.posted
        prompts(monkeypatch)
    else:
        assert not asked and not esc.events
    err = capsys.readouterr().err
    assert "question" in err and ("Restore" in err or "F escalate" in err)
    assert esc.docs["j"]["phase"] == "escalated"
    path.write_bytes(original)
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    assert len(esc.posted) == 1 and esc.events[-3:] == ["answers", "reopen", "label"]


def test_interrupted_changed_tip(esc, monkeypatch, capsys):
    """An interrupted resolve still checks the actual checkout before authentication."""
    d = esc.docs["j"]
    d["resolve"] = {"escalated_at": d["escalated_at"], "head": d["pushed_head"]}
    d["asked_local"] = {"head": d["pushed_head"], "pushed": d["pushed_head"]}
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    monkeypatch.setattr(F, "head", lambda job: "d" * 40)
    saved = F.load("j")
    seen = prompts(monkeypatch)
    capsys.readouterr()
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 1
    assert "worktree" in capsys.readouterr().err
    assert not seen and not esc.events and not esc.posted and F.load("j") == saved


@pytest.mark.parametrize("state", ["current", "legacy"])
def test_resolve_pr_changed_during_auth(esc, monkeypatch, capsys, state):
    """Another push while the owner authenticates needs review before any waiver or post."""
    d = esc.docs["j"]
    if state == "legacy":
        d["resolve"] = {"escalated_at": d["escalated_at"], "head": d["pushed_head"]}
        d.pop("asked_q", None)
    else:
        d["asked_q"] = F.chat_qhash(F.chat_question(d))
    seen = prompts(monkeypatch)

    def confirm(lines):
        seen.append(lines)
        monkeypatch.setattr(F, "pr_head", lambda doc: "d" * 40)
        return True

    monkeypatch.setattr(F, "_owner_authenticate", confirm)
    before = F.load("j")
    capsys.readouterr()
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 1
    err = capsys.readouterr().err
    assert "PR" in err and "--to review" not in err and "review the new revision" in err
    assert "synchronize" in err and "fresh decision" in err
    assert "F reopen j" in err and "Synchronize only" in err
    assert len(seen) == 1 and not esc.events and not esc.posted and F.load("j") == before


REAL_HEAD = F.head


@pytest.mark.parametrize("state", ["alias", "wrong", "switch", "advance", "valid",
                                   "peer", "peer-auth", "peer-post", "peer-same", "peer-no-marker",
                                   "switch-no-marker", "missing-fallback", "missing-recorded", "alias-no-marker", "wrong-no-marker",
                                   "legacy-wrong", "legacy-switch", "peer-post-pr", "peer-sync-pr", "peer-standalone", "local-standalone",
                                   "current-standalone", "switch-standalone", "retry-standalone",
                                   "retained-standalone", "missing-standalone", "dirty-standalone",
                                   "dirty-legacy-standalone", "dirty-no-marker",
                                   "dirty-resolve", "dirty-auth", "dirty-auth-standalone"])
def test_first_interrupted(esc, jobs, monkeypatch, tmp_path, capsys, state):
    """A legacy approval must still refer to the reviewed checkout before and after authentication."""
    from test_factory import REAL_ENSURE, git_repo, sh
    from test_resolve import changes_on

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    h = sh("git", "rev-parse", "HEAD", cwd=repo)
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F.CTX, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "head", REAL_HEAD)
    path = jobs / "j" / "decision.md"
    path.write_text(f"ESCALATE\nKIND: DEFECT\nHEAD: {h}\n\n## For the human\nRetry this work?\n")
    esc.docs["j"].update(kind="DEFECT", escalated_stage="approve", pr=None, pushed_head=None,
                         pr_review_changes=None, lenses_round={"3": ["xmodel"]},
                         retry_push={"head": h, "round": 3}, branch="factory/j")
    F.write_local(dict(F.load("j"), worktree=str(repo)))
    changes_on(jobs, "xmodel", h=h)
    d = esc.docs["j"]
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    seen = prompts(monkeypatch)
    esc.failing.add("post_comment")
    cmd = ["resolve", "j", "--waive", "xmodel", "--to", "approve"]
    assert call(F.dispatch, cmd) == 4 and len(seen) == 1 and F.resolving(F.load("j"))
    esc.failing.clear()
    esc.docs["j"].pop("asked_q")
    if state in ("peer-post-pr", "peer-sync-pr", "legacy-wrong", "legacy-switch",
                 "local-standalone", "retained-standalone", "missing-standalone"):
        d = esc.docs["j"]
        d.update(pr=7, pushed_head=h)
        d.pop("retry_push")
        if state.startswith("legacy"):
            d.pop("escalated_stage")
        sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
        monkeypatch.setattr(F, "pr_head", lambda doc: F.remote_head(doc))
    if state.startswith("peer"):
        # A PR need not exist for another checkout to publish the branch.
        peer = tmp_path / "peer"
        sh("git", "worktree", "add", "-q", "--detach", str(peer), h, cwd=repo)
        if state != "peer-same":
            sh("git", "commit", "--allow-empty", "-qm", "Other work", cwd=peer)
        if state in ("peer-no-marker", "peer-standalone"):
            esc.docs["j"].pop("retry_push")

        def publish():
            sh("git", "push", "-q", "origin", "HEAD:refs/heads/factory/j", cwd=peer)

        if state in ("peer-post", "peer-post-pr"):
            original = esc.post_comment

            def after_post(*args, **kw):
                result = original(*args, **kw)
                publish()
                return result

            monkeypatch.setattr(esc, "post_comment", after_post)
        elif state == "peer-sync-pr":
            sync = F.sync_worktree

            def after_setup(doc):
                monkeypatch.setattr(F, "sync_worktree", sync)
                publish()
                return sync(doc)

            monkeypatch.setattr(F, "sync_worktree", after_setup)
        elif state != "peer-auth":
            publish()
    if state in ("switch-no-marker", "alias-no-marker", "wrong-no-marker"):
        esc.docs["j"].pop("retry_push")
        esc.docs["j"]["escalated_stage"] = "review"
    if state in ("current-standalone", "switch-standalone", "dirty-no-marker", "dirty-legacy-standalone"):
        esc.docs["j"].pop("retry_push")
    if state == "dirty-legacy-standalone":
        esc.docs["j"].pop("escalated_stage")
    if state == "local-standalone":
        sh("git", "commit", "--allow-empty", "-qm", "Unpublished edits", cwd=repo)
        local = sh("git", "rev-parse", "HEAD", cwd=repo)
    if state in ("retained-standalone", "missing-standalone"):
        sh("git", "switch", "-q", "develop", cwd=repo)
        if state == "missing-standalone":
            sh("git", "branch", "-m", "factory/j", "elsewhere", cwd=repo)
        if REAL_REWORK_TIP:
            monkeypatch.setattr(F, "local_rework_tip", REAL_REWORK_TIP)
        F.write_local(dict(F.load("j"), worktree=str(tmp_path / "missing")))
    if state == "missing-recorded":
        sh("git", "switch", "-q", "develop", cwd=repo)
        esc.docs["j"].pop("retry_push")
        F.write_local(dict(F.load("j"), worktree=str(tmp_path / "missing")))
    if state == "missing-fallback":
        sh("git", "switch", "-q", "develop", cwd=repo)
        fallback = F.CTX.WORKTREES / "factory-j"
        sh("git", "worktree", "add", "-q", str(fallback), "factory/j", cwd=repo)
        F.write_local(dict(F.load("j"), worktree=str(tmp_path / "missing")))
    if state in ("alias", "alias-no-marker"):
        alias = tmp_path / "alias"
        alias.symlink_to(repo, target_is_directory=True)
        F.write_local(dict(F.load("j"), worktree=str(alias)))
    if state in ("wrong", "legacy-wrong", "wrong-no-marker"):
        sh("git", "switch", "-q", "develop", cwd=repo)

    def confirm(lines):
        seen.append(lines)
        if state in ("switch", "switch-no-marker", "legacy-switch", "switch-standalone"):
            sh("git", "switch", "-q", "develop", cwd=repo)
        if state == "advance":
            sh("git", "commit", "--allow-empty", "-qm", "More work", cwd=repo)
        if state == "peer-auth":
            publish()
        if state.startswith("dirty-auth"):
            (repo / "local").write_text("keep")
        return True

    monkeypatch.setattr(F, "_owner_authenticate", confirm)
    esc.events.clear()
    seen.clear()
    before = F.load("j")
    capsys.readouterr()
    if state in ("dirty-resolve", "dirty-standalone", "dirty-no-marker", "dirty-legacy-standalone"):
        (repo / "local").write_text("keep")
    if state.endswith("-standalone"):
        note = tmp_path / "note"
        note.write_text(PRIVATE)
        code = call(F.cmd_reopen, "j", ["--to", "approve", "--note", str(note)])
    else:
        code = call(F.dispatch, cmd)
    if state.startswith("dirty-"):
        assert code == 1 and "uncommitted" in capsys.readouterr().err
        assert len(seen) == int(state.startswith("dirty-auth"))
        assert F.load("j") == before and not esc.events and not esc.posted
        assert (repo / "local").read_text() == "keep"
        (repo / "local").unlink()
        retry = prompts(monkeypatch)
        if state.endswith("-standalone"):
            assert call(F.cmd_reopen, "j", ["--to", "approve", "--note", str(note)]) == 0
            assert not esc.posted
        else:
            assert call(F.dispatch, cmd) == 0 and len(esc.posted) == 1
        assert len(retry) == 1 and F.load("j")["phase"] == "approve" and F.head(F.load("j")) == h
    elif state in ("valid", "peer-same"):
        assert code == 0 and len(seen) == 1 and F.load("j")["phase"] == "approve"
        assert sh("git", "rev-parse", "HEAD", cwd=repo) == h
    elif state == "retained-standalone":
        assert code == 0 and F.load("j")["phase"] == "approve"
        assert len(seen) == 1 and h in " ".join(seen[0]) and not esc.posted
        assert F.head(F.load("j")) == h
    elif state == "missing-standalone":
        assert code == 1 and F.load("j") == before and not seen and not esc.events and not esc.posted
        assert "branch" in capsys.readouterr().err and not (F.CTX.WORKTREES / "factory-j").exists()
    elif state in ("current-standalone", "switch-standalone", "retry-standalone"):
        assert len(seen) == 1 and f"reviewed head {h}" in seen[0]
        if state == "switch-standalone":
            assert code == 1 and F.load("j") == before and not esc.events and not esc.posted
            assert sh("git", "branch", "--show-current", cwd=repo) == "develop"
        else:
            assert code == 0 and F.load("j")["phase"] == "approve" and not esc.posted
            assert sh("git", "rev-parse", "HEAD", cwd=repo) == h
    elif state == "local-standalone":
        assert code == 1 and F.load("j") == before and not seen and not esc.events and not esc.posted
        assert sh("git", "rev-parse", "HEAD", cwd=repo) == local != h
    elif state.startswith("peer"):
        assert code == 1 and sh("git", "rev-parse", "HEAD", cwd=repo) == h
        assert F.load("j")["pushed_head"] == before["pushed_head"] and F.load("j")["phase"] == "escalated"
        assert "branch" in capsys.readouterr().err
        assert len(seen) == int(state in ("peer-auth", "peer-post", "peer-post-pr", "peer-sync-pr"))
        if state in ("peer-post", "peer-post-pr", "peer-sync-pr"):
            assert len(esc.posted) == 1 and "reopen" not in esc.events and "label" not in esc.events
        else:
            assert not esc.events and not esc.posted and F.load("j") == before
        sh("git", "push", "-q", "origin", "--delete", "factory/j", cwd=repo)
        if state.endswith("-pr"):
            sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
        prompts(monkeypatch)
        assert call(F.dispatch, cmd) == 0 and len(esc.posted) == 1
        assert F.load("j")["phase"] == "approve" and sh("git", "rev-parse", "HEAD", cwd=repo) == h
    else:
        err = capsys.readouterr().err
        assert code == 1 and "worktree" in err
        if state in ("missing-fallback", "missing-recorded", "legacy-wrong", "alias-no-marker", "wrong-no-marker"):
            result = F.collect_answers(before)
            problem = result.get("reply_problem") or ""
            assert not result["answers"] and "recorded worktree" in problem and problem in err
        assert len(seen) == int(state in ("switch", "switch-no-marker", "legacy-switch", "advance"))
        assert not esc.events and not esc.posted and F.load("j") == before
        if state == "missing-fallback":
            sh("git", "worktree", "move", str(fallback), before["worktree"], cwd=repo)
            assert call(F.dispatch, cmd) == 0 and len(seen) == 1
            assert F.load("j")["phase"] == "approve" and len(esc.posted) == 1


REAL_REWORK_TIP = getattr(F, "local_rework_tip", None)

@pytest.mark.parametrize("state", ["ahead", "changed", "moved", "absent", "held", "changes"])
def test_interrupted_rework(chat, monkeypatch, tmp_path, state):
    """An interrupted approval can later return to build after the waiver is cleared."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F.CTX, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "head", REAL_HEAD)
    if REAL_REWORK_TIP:
        monkeypatch.setattr(F, "local_rework_tip", REAL_REWORK_TIP)
    old = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    make_job(chat["jobs"], JOB, phase="escalated", pr=7, round=1, branch="factory/j", pushed_head=old,
             kind="POLICY", escalated_at=ASKED, worktree=str(repo), escalated_stage="review",
             resolve={"escalated_at": ASKED, "head": old, "waive": ["pr_review"]})
    store = chat["store"]
    d = store.docs[JOB]
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    if state == "held":
        d.update(pr_review="waived:" + old, pr_review_changes=old)
    if state == "changes":
        d.update(pr_review_changes=old)
        d.pop("escalated_stage")  # An older job still has a PR and an interrupted resolution.
    moved = state in ("moved", "held", "changes")
    if state == "absent":
        sh("git", "switch", "-q", "develop", cwd=repo)
        sh("git", "branch", "-m", "factory/j", "elsewhere", cwd=repo)
        F.write_local(dict(F.load(JOB), worktree=str(tmp_path / "missing")))
    else:
        sh("git", "commit", "--allow-empty", "-qm", "Next revision", cwd=repo)
        new = sh("git", "rev-parse", "HEAD", cwd=repo)
        if moved:
            sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    note = tmp_path / "terminal.md"
    note.write_text(PRIVATE)
    before = F.load(JOB)
    assert F.resolving(before)
    seen = []

    def confirm(lines):
        seen.append(" ".join(lines))
        if state == "changed":
            sh("git", "commit", "--allow-empty", "-qm", "New work during authentication", cwd=repo)
        return state != "ahead"

    as_owner(monkeypatch)
    monkeypatch.setattr(F, "_owner_authenticate", confirm)
    target = "approve" if state == "held" else "build"
    if state in ("held", "changes"):
        other = "build" if state == "held" else "approve"
        assert call(F.cmd_reopen, JOB, ["--to", other, "--note", str(note)]) == 1
        assert not seen and F.load(JOB) == before
    assert call(F.cmd_reopen, JOB, ["--to", target, "--note", str(note)]) == 1
    assert not store.removed and not store.notes
    if state == "absent":
        assert not seen and F.load(JOB) == before
        assert not (F.CTX.WORKTREES / f"factory-{JOB}").exists()
        return
    assert len(seen) == 1 and new in seen[0] and ("Synchronize only" in seen[0]) == moved
    if moved:
        parked = F.load(JOB)
        assert F.resolving(parked) and parked["pushed_head"] == new and not parked.get("reopens")
    else:
        assert F.load(JOB) == before



@pytest.mark.parametrize("state", ["sensitive", "resolve", "interrupted",
                                   "sensitive-branch", "resolve-branch", "interrupted-branch"])
def test_terminal_checkout_conflict(esc, jobs, monkeypatch, capsys, tmp_path, state):
    """An unusable checkout is a worker problem before any owner waiver or prompt."""
    from test_factory import REAL_ENSURE, git_repo, sh

    d = esc.docs["j"]
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "remote_head", lambda job: job["pushed_head"])
    if state.endswith("-branch"):
        state = state.removesuffix("-branch")
        wt = git_repo(tmp_path)
        sh("git", "switch", "-q", "develop", cwd=wt)
        if REAL_REWORK_TIP:
            monkeypatch.setattr(F, "local_rework_tip", REAL_REWORK_TIP)
        reason = "worktree"
    else:
        wt = tmp_path / "alias"
        wt.symlink_to(jobs, target_is_directory=True)
        reason = "symlink"
    if state == "sensitive":
        d.update(kind="SENSITIVE", decision={"kind": "SENSITIVE", "verdict": "ESCALATE"})
        path = jobs / "j" / "decision.md"
        path.write_text(path.read_text().replace("KIND: POLICY", "KIND: SENSITIVE"))
    if state == "interrupted":
        d["resolve"] = {"escalated_at": d["escalated_at"], "head": d["pushed_head"]}
    d["asked_q"] = F.chat_qhash(F.chat_question(d))
    F.write_local(dict(F.load("j"), worktree=str(wt)))
    before = F.load("j")
    seen = prompts(monkeypatch)
    capsys.readouterr()
    if state == "sensitive":
        note = tmp_path / "note.md"
        note.write_text(CORRECTION)
        code = call(F.cmd_reopen, "j", ["--to", "build", "--note", str(note)])
    else:
        code = call(F.dispatch, ["resolve", "j", *RESOLVE])
    assert code == 1 and reason in capsys.readouterr().err
    assert not seen and not esc.events and not esc.posted and F.load("j") == before


@pytest.mark.parametrize("state", ["deferred", "missing"])
def test_unsettled_approval(chat, monkeypatch, capsys, state):
    """A timestamp alone cannot settle provisional decisions or review dissent."""
    head = "a" * 40
    make_job(chat["jobs"], JOB, phase="pr-open", pr=7, kind="POLICY", pushed_head=head,
             asked_at=ASKED, escalated_at=None, provisional={"asked": ASKED},
             xmodel_dissent={"1": {"asked": ASKED, "head": head}})
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, "linear", stage=None)
    if state == "deferred":
        assert call(F.cmd_defer_answer, JOB) == 0
    else:
        rows.pop()
        assert answers(capsys)[0] == 1
    d = F.load(JOB)
    assert d["answered"]["deferred"] and F.provisional_problem(d)
    assert not F.dissent_ok(d, "1", head, "APPROVE", None)
    rows.append(reply(rows[0], "new", CORRECTION, "2026-11-24T11:06:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    d = F.load(JOB)
    assert not F.provisional_problem(d) and F.dissent_ok(d, "1", head, "APPROVE", None)


@pytest.mark.parametrize("state", ["held", "no-hash", "resolving"])
def test_waiter_guidance(chat, monkeypatch, capsys, state):
    """A parked prerequisite must not invent an answer or another owner request."""
    d = chat["store"].docs[JOB]
    if state == "held":
        d["hold"] = "paused"
    elif state == "resolving":
        d["resolve"] = {"escalated_at": ASKED}
    else:
        d.pop("asked_q")
    make_job(chat["jobs"], "dependent", linear="GOO-2", phase="blocked",
             waits_on=[{"job": JOB, "kind": "migration"}])
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON JOB: 1" in text and "answer GOO-1's question" not in text
    assert "processing the answer" not in text
    assert {"held": "on hold", "no-hash": "F escalate", "resolving": "F resolve"}[state] in text


@pytest.mark.parametrize("state", ["pending", "saved", "unrecorded", "deferred", "prior",
                                  "old-time", "stale-file", "saved-file", "missing"])
def test_other_mac_digest(chat, monkeypatch, capsys, state):
    """Only the shared ask and receipt describe the remote decision."""
    if state in ("saved", "deferred", "prior", "old-time", "stale-file", "saved-file", "missing"):
        rows = submit(chat, monkeypatch, capsys, "linear")
        if state == "missing":
            rows.pop()
            assert answers(capsys)[0] == 1
    if state == "deferred":
        assert call(F.cmd_defer_answer, JOB) == 0
    d = chat["store"].docs[JOB]
    if state in ("prior", "stale-file"):
        d["asked_q"] = F.chat_qhash("Which checks should run?")
    if state == "old-time":
        d["answered"]["at"] = ASKED
    d["home"] = "other-mac"
    if state == "unrecorded":
        d.pop("asked_q")
    path = chat["jobs"] / JOB / "decision.md"
    if state in ("stale-file", "saved-file"):
        path.write_text(path.read_text().replace("May CI skip", "Outdated question"))
    else:
        path.unlink()
    text = digest(chat, monkeypatch, capsys)
    assert "home Mac" in text and "F escalate" not in text and "Outdated" not in text
    waiting = state in ("pending", "deferred", "prior", "old-time", "stale-file")
    assert f"WAITING ON HUMAN: {int(waiting)}" in text
    if state in ("saved", "saved-file"):
        assert "answer recorded, awaiting processing" in text
    if state == "missing":
        assert "checking the last recorded reply again" in text


@pytest.mark.parametrize("state", ["no-hash", "rewrite"])
def test_stale_approval(chat, monkeypatch, capsys, state):
    """An obsolete reply must not retire a pending decision on re-escalation."""
    submit(chat, monkeypatch, capsys, "linear")
    d = chat["store"].docs[JOB]
    d["open_question"] = {"asked": ASKED, "kind": "POLICY"}
    if state == "no-hash":
        d.pop("asked_q")
    else:
        # Neither the old receipt nor the edited file matches the recorded ask.
        d["asked_q"] = F.chat_qhash("Which checks should run?")
        path = chat["jobs"] / JOB / "decision.md"
        path.write_text(path.read_text().replace("May CI skip", "Should CI run"))
    assert not F.current_answer(d)
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    assert F.load(JOB).get("open_question") and not chat["store"].removed


@pytest.mark.parametrize("state", ["valid", "deferred", "head", "round"])
def test_earlier_ask(chat, monkeypatch, capsys, state):
    """A new question on this job must not resurrect a settled earlier one."""
    d = chat["store"].docs[JOB]
    d["open_question"] = {"asked": ASKED, "kind": "POLICY"}
    submit(chat, monkeypatch, capsys, "linear")
    if state == "deferred":
        assert call(F.cmd_defer_answer, JOB) == 0
    elif state == "head":
        chat["store"].docs[JOB]["pushed_head"] = "b" * 40
    elif state == "round":
        chat["store"].docs[JOB]["round"] += 1
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("May CI skip", "Should CI run"))
    if state == "round":
        # A mixed snapshot cannot be posted. A new decision in the current
        # round can be posted, but cannot consume the previous round's reply.
        assert call(F.cmd_escalate, JOB, "POLICY") == 1
        shared = chat["store"].docs[JOB]
        shared["decision"]["round"] = shared["round"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    current = F.load(JOB)
    assert ("open_question" in current) == (state != "valid")
    assert not current.get("answered") and not F.current_answer(current)
    assert not chat["store"].removed and call(F.cmd_reopen, JOB, []) == 1


@pytest.mark.parametrize("kind", ["POLICY", "SENSITIVE"])
@pytest.mark.parametrize("step", ["auth", "sync"])
def test_terminal_question_changed(chat, monkeypatch, capsys, kind, step):
    """Reopening must apply to the same decision shown at authentication."""
    store = chat["store"]
    folder = chat["jobs"] / JOB
    path = folder / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: {kind}"))
    store.docs[JOB]["kind"] = kind
    note = folder.parent.parent / "decision-note.md"
    note.write_text(PRIVATE)
    args = ["--to", "approve", "--note", str(note)]
    before = F.load(JOB)

    def change():
        path.write_text(path.read_text().replace("May CI skip", "Should CI run"))

    with monkeypatch.context() as m:
        asked = prompts(m)
        if step == "auth":
            m.setattr(F, "_owner_authenticate", lambda req: asked.append(req) or change() or True)
            m.setattr(F, "ensure_worktree", lambda d: pytest.fail("authorization is stale"))
        else:
            m.setattr(F, "sync_worktree", lambda d: change())
        assert call(F.cmd_reopen, JOB, args) == 1
    assert len(asked) == 1 and "changed" in capsys.readouterr().err
    assert F.load(JOB) == before and path.exists() and not (folder / "decision-1.md").exists()
    assert not store.removed and not store.posted
    prompted = prompts(monkeypatch)
    assert call(F.cmd_reopen, JOB, args) == 0 and len(prompted) == 1


def test_protected_flag_repair(chat, monkeypatch, capsys):
    """Missing ordinary reply metadata must not retire a protected job's notes."""
    store = chat["store"]
    d = store.docs[JOB]
    d["kind"] = "SENSITIVE"
    d.pop("asked_q")
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", "KIND: SENSITIVE"))
    os.utime(path, (F.epoch(ASKED),) * 2)
    store.notes["GOO-1"] = [dict(id="existing", body="Owner: " + PRIVATE, user=LINEAR_ME, createdAt=LATER)]
    assert call(F.cmd_escalate, JOB, "SENSITIVE") == 0
    parked = F.load(JOB)
    assert parked["escalated_at"] == ASKED and not F.question_id(parked)
    capsys.readouterr()
    code, report = answers(capsys)
    assert code == 0 and [r["body"] for r in report["answers"]] == ["Owner: " + PRIVATE]
    assert call(F.cmd_reopen, JOB, ["--to", "approve", "--note", str(path.with_name("answers.md"))]) == 1
    assert not store.removed and not store.posted and F.load(JOB)["phase"] == "escalated"


def test_edited_terminal_note(chat, monkeypatch, capsys):
    """An owner's own updated written decision requires terminal authentication."""
    check_edited_note(chat, monkeypatch, capsys, "approve")


def test_edited_terminal_rework(chat, monkeypatch, capsys):
    """The owner can choose rework instead of approval on the same recorded ask."""
    check_edited_note(chat, monkeypatch, capsys, "build")


def check_edited_note(chat, monkeypatch, capsys, target):
    folder = chat["jobs"] / JOB
    make_job(chat["jobs"], JOB, phase="pr-open", pr=7, kind="POLICY", asked_at=ASKED)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    submit(chat, monkeypatch, capsys, "linear", stage=None)
    note = folder / "answers.md"
    note.write_text(note.read_text().replace(PRIVATE, CORRECTION))
    args = ["--to", target, "--note", str(note)]
    assert call(F.cmd_reopen, JOB, args) == 1
    asked = prompts(monkeypatch)
    assert call(F.cmd_reopen, JOB, args) == 0
    assert len(asked) == 1 and F.load(JOB)["phase"] == target
    assert CORRECTION in (folder / "answers-1.md").read_text()
    assert not F.load(JOB)["answer_cleanup"].get("latest_reply_id")


@pytest.mark.parametrize("state", ["current", "deferred", "changed", "denied", "unanswered",
                         "removed", "moved", "approval-change", "approval-missing",
                         "approval-stale", "approval-saved", "build-saved", "diverged-saved", "moved-saved",
                         "reverted", "moved-again"])
def test_terminal_local_note(chat, monkeypatch, capsys, tmp_path, state):
    """A fresh terminal note is separate from an earlier reply on the same PR."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    sh("git", "switch", "-q", "develop", cwd=repo)
    wt = tmp_path / "job-branch"
    sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
    published = sh("git", "rev-parse", "HEAD", cwd=wt)
    make_job(chat["jobs"], JOB, phase="review", pr=7, branch="factory/j",
             pushed_head=published, worktree=str(wt))
    store = chat["store"]
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    rows = store.notes["GOO-1"]
    root, = rows
    if state not in ("unanswered", "approval-change", "approval-missing"):
        rows.append(reply(root, "one", PRIVATE, "2099-12-04T12:04:00Z"))
        capsys.readouterr()
        assert answers(capsys)[1]["status"] == "saved"
        if state != "current":
            assert call(F.cmd_defer_answer, JOB) == 0
    prior = list(rows)
    sh("git", "commit", "--allow-empty", "-qm", "Additional local work", cwd=wt)
    local = sh("git", "rev-parse", "HEAD", cwd=wt)
    note = tmp_path / "rework.md"
    note.write_text(CORRECTION)
    if state.endswith("-saved"):
        note = chat["jobs"] / JOB / "answers.md"
    args = ["--to", "approve" if state.startswith("approval-") else "build", "--note", str(note)]
    before = F.load(JOB)
    assert call(F.cmd_reopen, JOB, args) == 1
    assert F.load(JOB) == before and rows == prior and not store.removed
    seen = prompts(monkeypatch)

    def authorize(lines):
        seen.append(lines)
        if state in ("changed", "unanswered", "approval-change"):
            sh("git", "commit", "--allow-empty", "-qm", "Changed again", cwd=wt)
        return state != "denied"

    if state in ("moved", "moved-saved", "diverged-saved", "reverted", "moved-again"):
        start = published if state == "diverged-saved" else local
        sh("git", "switch", "-q", "-c", "new-commit", start, cwd=repo)
        sh("git", "commit", "--allow-empty", "-qm", "New published work", cwd=repo)
        moved = sh("git", "rev-parse", "HEAD", cwd=repo)
        if state == "moved-again":
            sh("git", "commit", "--allow-empty", "-qm", "Another published change", cwd=repo)
            sh("git", "push", "-q", "origin", "HEAD:factory/j", cwd=repo)
            latest = sh("git", "rev-parse", "HEAD", cwd=repo)
            monkeypatch.setattr(F, "remote_head", lambda d: latest if seen else moved)
        elif state == "reverted":
            # During authentication the remote returns to its earlier state.
            monkeypatch.setattr(F, "remote_head", lambda d: published if seen else moved)
        else:
            sh("git", "push", "-q", "origin", "HEAD:factory/j", cwd=repo)
    if state in ("removed", "approval-missing"):
        def remove(d):
            REAL_ENSURE(d)
            sh("git", "worktree", "remove", str(wt), cwd=repo)

        monkeypatch.setattr(F, "ensure_worktree", remove)
    monkeypatch.setattr(F, "_owner_authenticate", authorize)
    code = call(F.cmd_reopen, JOB, args)
    if state in ("approval-stale", "approval-saved", "build-saved", "diverged-saved"):
        assert code == 1 and F.load(JOB) == before and rows == prior and not store.removed
        assert not seen and "local rework" in capsys.readouterr().err
        return
    if state in ("moved", "moved-saved", "moved-again"):
        assert moved in " ".join(seen[0]) and "fresh decision" in " ".join(seen[0])
        parked = F.load(JOB)
        assert code == 1 and parked["phase"] == "escalated"
        assert parked["pushed_head"] == (latest if state == "moved-again" else moved)
        assert not parked.get("answered") and not parked.get("reopens") and not store.removed
        assert len(rows) == 3 and rows[-1]["id"] == F.question_id(parked) != root["id"]
    elif state in ("changed", "denied", "unanswered", "removed", "approval-change", "approval-missing", "reverted"):
        assert code == 1 and F.load(JOB) == before and rows == prior and not store.removed
    else:
        assert code == 0 and len(store.removed) == 1 and len(rows) == 3
        done = F.load(JOB)
        assert done["phase"] == "build" and not done["reopens"][-1]["answered"]
        assert not done["answer_cleanup"].get("latest_reply_id")
        assert (chat["jobs"] / JOB / done["reopens"][-1]["note"]).read_text() == CORRECTION
    assert len(seen) == 1 and local in " ".join(seen[0]) and published in " ".join(seen[0])


@pytest.mark.parametrize("state", ["current", "published", "gone", "diverged", "approve", "new-note"])
def test_reviewed_local_note(chat, monkeypatch, capsys, tmp_path, state):
    """A reviewed local commit can still diverge from a newer published PR."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    published = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "switch", "-q", "develop", cwd=repo)
    wt = tmp_path / "job-branch"
    sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
    sh("git", "commit", "--allow-empty", "-qm", "Reviewed local change", cwd=wt)
    local = sh("git", "rev-parse", "HEAD", cwd=wt)
    make_job(chat["jobs"], JOB, phase="review", pr=7, branch="factory/j",
             pushed_head=published, worktree=str(wt))
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {local}"))
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    store = chat["store"]
    rows = store.notes["GOO-1"]
    root, = rows
    rows.append(reply(root, "one", PRIVATE, "2099-12-04T12:04:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    assert call(F.cmd_defer_answer, JOB) == 0
    before = F.load(JOB)
    assert before["pushed_head"] == published and before["answered"]["deferred"] is True
    if state == "published":
        sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    elif state == "gone":
        monkeypatch.setattr(F, "remote_head", lambda d: None)
    elif state != "current":
        sh("git", "switch", "-q", "-c", "new-commit", published, cwd=repo)
        sh("git", "commit", "--allow-empty", "-qm", "Separate published change", cwd=repo)
        sh("git", "push", "-q", "origin", "HEAD:factory/j", cwd=repo)
    note = path.parent / "answers.md"
    if state == "new-note":
        note = tmp_path / "new.md"
        note.write_text(CORRECTION)
    args = ["--to", "approve" if state == "approve" else "build", "--note", str(note)]
    seen = prompts(monkeypatch)
    code = call(F.cmd_reopen, JOB, args)
    after = F.load(JOB)
    if state == "current":
        assert code == 0 and len(seen) == 1 and after["phase"] == "build"
        assert len(store.removed) == 1 and len(rows) == 3
    elif state == "published":
        assert "fresh decision" in " ".join(seen[0])
        assert code == 1 and len(seen) == 1 and after["pushed_head"] == local
        assert after["phase"] == "escalated" and not after.get("answered") and not store.removed
        assert len(rows) == 3 and rows[-1]["id"] == F.question_id(after) != root["id"]
    else:
        assert code == 1 and after == before and len(rows) == 2 and not store.removed
        assert not seen
    assert sh("git", "rev-parse", "HEAD", cwd=wt) == local


@pytest.mark.parametrize("state", ["current", "changed", "missing", "diverged"])
def test_protected_local_note(chat, monkeypatch, tmp_path, state):
    """Terminal authority on protected work does not transfer to a different revision."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    published = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "switch", "-q", "develop", cwd=repo)
    wt = tmp_path / "protected"
    sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
    make_job(chat["jobs"], JOB, phase="escalated", kind="SENSITIVE", escalated_stage="review",
             escalated_at=ASKED, pr=7, branch="factory/j", pushed_head=published, worktree=str(wt))
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", "KIND: SENSITIVE"))
    note = tmp_path / "note.md"
    note.write_text(CORRECTION)
    args = ["--to", "build", "--note", str(note)]
    if state == "missing":
        monkeypatch.setattr(F, "remote_head", lambda d: None)
    elif state == "diverged":
        sh("git", "commit", "-qm", "Local work", "--allow-empty", cwd=wt)
        sh("git", "commit", "-qm", "Other work", "--allow-empty", cwd=repo)
        sh("git", "push", "-q", "origin", "HEAD:factory/j", cwd=repo)
    prior = F.load(JOB)
    assert call(F.cmd_reopen, JOB, args) == 1 and F.load(JOB) == prior
    seen = prompts(monkeypatch)

    def authenticate(request):
        seen.append(request)
        if state == "changed":
            sh("git", "commit", "-qm", "Change during authentication", "--allow-empty", cwd=wt)
        return True

    monkeypatch.setattr(F, "_owner_authenticate", authenticate)
    code = call(F.cmd_reopen, JOB, args)
    if state == "current":
        assert code == 0 and len(seen) == 1 and F.load(JOB)["phase"] == "build"
        assert "local rework " + published in seen[0]
        # A plain terminal decision is protected even without a collector header.
        saved = chat["jobs"] / JOB / "answers-1.md"
        assert saved.read_bytes() == note.read_bytes()
        before = F.load(JOB)
        assert F.saved_answer_problem(before) is None
        monkeypatch.setattr(F, "changed_files", lambda *args, **kwargs: [])
        for changed in (True, False):
            if changed:
                saved.write_text("Use a different decision.")
            else:
                saved.unlink()
            for _ in range(2):
                assert call(F.cmd_claim, JOB) == 1
                problems = F.approval_problems(F.load(JOB), published, "APPROVE\nHEAD: " + published)
                assert any("saved owner answer" in problem for problem in problems)
                assert F.load(JOB) == before and len(seen) == 1
    else:
        assert code == 1 and F.load(JOB) == prior
        assert len(seen) == int(state == "changed")
        assert not chat["store"].removed and not chat["store"].posted


def test_blocked_note(chat, monkeypatch, capsys):
    """A retry cannot re-use a retired decision in the blocked phase either."""
    old, new = "a" * 40, "b" * 40
    folder = chat["jobs"] / JOB
    make_job(chat["jobs"], JOB, phase="blocked", pr=7, pushed_head=old,
             worktree=str(folder.parent.parent), created=ASKED)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"createdAt": ASKED,
                                                   "comments": [gh_comment("Owner: " + PRIVATE, LATER)]})
    assert answers(capsys)[1]["status"] == "saved"
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    args = ["--to", "build", "--note", str(folder / "answers.md")]
    for _ in range(2):
        assert call(F.cmd_reopen, JOB, args) == 1
        parked = F.load(JOB)
        assert parked["phase"] == "blocked" and parked["pushed_head"] == new
        assert not F.current_answer(parked) and not chat["store"].posted


@pytest.mark.parametrize("channel", CHANNELS)
def test_legacy_requires_refresh(chat, monkeypatch, capsys, channel):
    """A previous receipt cannot replace the missing record of the original ask."""
    assert F.ANSWER_NEEDS_ASKED_Q is True
    rows = submit(chat, monkeypatch, capsys, channel)
    store = chat["store"]
    store.docs[JOB].pop("asked_q")
    d = F.load(JOB)
    assert F.question_changed(d) and not F.current_answer(d)
    rows[0]["issue_url"] = "https://linear.app/example/issue/GOO-1/decision"
    code, result = answers(capsys)
    assert code == 1 and "F escalate" in result["reply_problem"] and "reply_url" not in result
    assert not F.owner_replies(d, F.epoch(ASKED), [], rows)[0]
    assert call(F.cmd_chat_pending) == 1
    assert call(F.cmd_reopen, JOB, []) == 1
    for _ in range(2):
        assert call(F.cmd_escalate, JOB, "POLICY") == 0
    current = F.load(JOB)
    assert current["rev"] == d["rev"] + 1 and not current.get("answered")
    root, = [r for r in rows if r["id"] == F.question_id(current)]
    assert root["id"] != rows[0]["id"] and not store.removed
    root["issue_url"] = rows[0]["issue_url"]
    rows.append(reply(rows[0], "wrong", PRIVATE, "2099-12-04T12:02:00Z"))
    capsys.readouterr()
    code, pending = answers(capsys)
    assert code == 1 and pending.get("reply_url") == f"{root['issue_url']}#comment-{root['id']}"
    rows.append(reply(root, "new", CORRECTION, "2099-12-04T12:03:00Z"))
    assert [a["body"] for a in answers(capsys)[1]["answers"]] == [CORRECTION]
    assert call(F.cmd_reopen, JOB, []) == 0 and len(store.removed) == 1


@pytest.mark.parametrize("delivery", ["retry", "edited", "root-late"])
def test_renewed_handoff(chat, monkeypatch, capsys, delivery):
    """An explicit legacy handoff belongs only under the refreshed question."""
    store = chat["store"]
    store.docs[JOB].pop("asked_q")
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    rows = store.notes["GOO-1"]
    root, = rows
    assert root["id"] == F.question_id(F.load(JOB))
    text = f"owner: {JOB} {PRIVATE}"
    at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=1)).isoformat()
    chat["clock"]["ts"] = at
    write_transcript(chat["tp"], [user_entry(text, ts=at)])
    hook(monkeypatch, capsys, prompt_payload(text, str(chat["tp"])))
    monkeypatch.setenv("FACTORY_HOST", "other")
    if delivery == "root-late":
        rows.clear()
        assert answers(capsys)[0] == 4
        assert not rows
        rows.append(root)
    if delivery == "edited":
        root["editedAt"] = at
        assert answers(capsys)[0] == 4
        assert rows == [root]
        return
    if delivery == "retry":
        send = store.post_comment

        def lost(*a, **kw):
            send(*a, **kw)
            raise F.StoreError("response not delivered")

        with monkeypatch.context() as m:
            m.setattr(store, "post_comment", lost)
            assert answers(capsys)[0] == 4
    code, out = answers(capsys)
    assert len(rows) == 2 and rows[1].get("parentId") == root["id"]
    assert code == 0 and out["deferred"] and out["file"] is None
    monkeypatch.setenv("FACTORY_HOST", "mini")
    code, out = answers(capsys)
    assert code == 0 and len(out["answers"]) == 1 and PRIVATE in out["answers"][0]["body"]
    assert len(rows) == 2 and not store.removed


@pytest.mark.parametrize("source", ["linear", "github"])
def test_legacy_uncollected_clock(chat, monkeypatch, capsys, source):
    """An unseen flat comment can be dated ahead of the replacement ask."""
    store = chat["store"]
    shared = store.docs[JOB]
    shared.pop("asked_q")
    shared["pr"] = 7
    shared["escalated_stage"] = "build"
    rows = store.notes["GOO-1"] = []
    github = []
    at = "2099-12-04T12:03:00Z"
    if source == "github":
        github.append(gh_comment("Owner: " + PRIVATE, at))
    else:
        rows.append(dict(id="flat", user=LINEAR_ME, body="Owner: " + PRIVATE, createdAt=at))
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": github})
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    d = F.load(JOB)
    root = rows[-1]
    assert root["id"] == F.question_id(d)
    assert not F.has_new_reply(d, rows, F.time.monotonic() + 10)
    capsys.readouterr()
    assert answers(capsys)[0] == 1 and not F.load(JOB).get("answered")
    rows.append(reply(root, "new", CORRECTION, "2099-12-04T12:02:00Z"))
    assert [a["body"] for a in answers(capsys)[1]["answers"]] == [CORRECTION]
    assert call(F.cmd_reopen, JOB, []) == 0 and len(store.removed) == 1


def test_legacy_edited_discovery(chat, monkeypatch, capsys):
    """An edit cannot turn a worker's refresh into an impossible owner request."""
    monkeypatch.setattr(F, "git", lambda *a, **k: "")
    store = chat["store"]
    F.post_question(F.load(JOB))
    rows = store.notes["GOO-1"]
    rows.append(dict(reply(rows[0], "edited", PRIVATE, LATER), editedAt="2099-12-04T12:04:00Z"))
    store.docs[JOB].pop("asked_q")
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 0" in text and "F escalate" in text
    F.cmd_claimable(["GOO-1"])
    scan = json.loads(capsys.readouterr().out)
    assert not scan["resume"] and not scan.get("needs_question") and not scan.get("reply_problem")
    assert "F escalate" in scan["taken"]["GOO-1"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    assert len(rows) == 3 and rows[-1]["id"] == F.question_id(F.load(JOB))
    assert not store.removed


@pytest.mark.parametrize("location", ["original", "copy", "reasked-copy", "legacy"])
def test_stale_pr_note(chat, monkeypatch, capsys, location):
    """An earlier decision cannot become an independent CI rework note."""
    folder = chat["jobs"] / JOB
    head = "a" * 40
    make_job(chat["jobs"], JOB, phase="pr-open", pr=7, pushed_head=head, kind="POLICY",
             worktree=str(folder.parent.parent), asked_at=ASKED, escalated_at=None)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    submit(chat, monkeypatch, capsys, "linear", stage=None)
    note = folder / "answers.md"
    if location != "original":
        other = folder.parent.parent / "old.md"
        other.write_bytes(note.read_bytes())
        note = other
    if location == "reasked-copy":
        head = "b" * 40
    monkeypatch.setattr(F, "remote_head", lambda d: head)
    monkeypatch.setattr(F, "head", lambda d: head)
    if location == "reasked-copy":
        assert call(F.cmd_reopen, JOB, ["--to", "approve"]) == 1
        assert F.load(JOB)["pushed_head"] == head and not F.load(JOB).get("answered")
    elif location == "legacy":
        chat["store"].docs[JOB].pop("asked_q")
    else:
        path = folder / "decision.md"
        path.write_text(path.read_text().replace("May CI skip", "Should CI run"))
    before = F.load(JOB)
    assert not F.current_answer(before)
    assert call(F.cmd_reopen, JOB, ["--to", "build", "--note", str(note)]) == 1
    if location == "legacy":
        assert "F escalate" in capsys.readouterr().err
    assert F.load(JOB) == before and not chat["store"].removed


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("phase", ["escalated", "pr-open"])
def test_moved_head(chat, monkeypatch, capsys, channel, phase):
    """The published branch moved after capture. Ask once for the new work."""
    store = chat["store"]
    old, new = "a" * 40, "b" * 40
    make_job(chat["jobs"], JOB, phase=phase, pr=7, kind="POLICY", pushed_head=old,
             worktree=str(chat["jobs"].parent), asked_at=ASKED,
             escalated_at=ASKED if phase == "escalated" else None)
    if phase == "pr-open" and channel == "linear":
        # An old job can still carry an earlier escalation timestamp.
        # It must not take precedence over the next PR question.
        store.docs[JOB]["escalated_at"] = ASKED
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, channel, stage="build" if phase == "escalated" else None)
    prior = F.load(JOB)
    assert F.current_answer(prior) and prior["answered"]["scope"]["head"] == old
    assert not F.pending_answer_label(prior)
    # Even if already fast-forwarded, sync_worktree changes the recorded head.
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    args = [] if phase == "escalated" else ["--to", "approve"]
    assert call(F.cmd_reopen, JOB, args) == 1
    current = F.load(JOB)
    assert current["phase"] == phase and current["pushed_head"] == new
    assert current["round"] == prior["round"] and not current.get("reopens")
    assert not F.current_answer(current) and not current.get("answer_cleanup")
    assert not store.removed and not any(r["parentId"] == rows[0]["id"] and r["body"] != PRIVATE for r in rows)
    assert F.epoch(F.answer_scope(current)["asked"]) > F.epoch(ASKED)
    capsys.readouterr()
    for _ in range(2):
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, args) == 1
    root, = [r for r in rows if r["id"] == F.question_id(current)]
    assert root["id"] != rows[0]["id"] and store.docs[JOB]["rev"] == prior["rev"] + 1
    rows.append(reply(root, "new", CORRECTION, "2099-12-04T12:03:00Z"))
    capsys.readouterr()
    assert [a["body"] for a in answers(capsys)[1]["answers"]] == [CORRECTION]
    assert call(F.cmd_reopen, JOB, args) == 0
    assert store.docs[JOB]["phase"] == ("build" if phase == "escalated" else "approve")
    assert [r["parentId"] for r in rows if r["body"].startswith("Factory ") and r["parentId"]] == [root["id"]]
    assert len(store.removed) == 1


def test_moved_explicit_answer(chat, monkeypatch, capsys):
    """Sync must retire the earlier answer and wait for a compatible decision."""
    old, new = "a" * 40, "b" * 40
    folder = chat["jobs"] / JOB
    path = folder / "decision.md"
    make_job(chat["jobs"], JOB, phase="escalated", pr=7, kind="POLICY", pushed_head=old,
             worktree=str(folder.parent.parent), escalated_at=ASKED)
    path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {old}"))
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, "linear", stage="build")
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    assert call(F.cmd_reopen, JOB, []) == 1
    parked = F.load(JOB)
    assert parked["pushed_head"] == new and not parked.get("answered") and not parked.get("asked_q")
    assert "PR revision" in capsys.readouterr().err
    assert len(rows) == 2 and not F.question_id(parked) and not chat["store"].removed
    # Simulate an authorized review of the new revision, with the same wording.
    path.write_text(path.read_text().replace(old, new))
    F.project_local(chat["store"].docs[JOB])
    assert call(F.cmd_ask_marker, JOB) == 1 and not F.collect_answers(F.load(JOB))["answers"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 0 and len(rows) == 3
    rows.append(reply(rows[-1], "fresh", CORRECTION, "2099-12-04T12:03:00Z"))
    capsys.readouterr()
    assert [a["body"] for a in answers(capsys)[1]["answers"]] == [CORRECTION]
    assert call(F.cmd_reopen, JOB, []) == 0 and len(chat["store"].removed) == 1


def test_moved_terminal_review(chat, monkeypatch, capsys):
    """A second escalation cannot post the old decision after sync recorded the new PR."""
    store = chat["store"]
    old, new = "a" * 40, "b" * 40
    folder = chat["jobs"] / JOB
    make_job(chat["jobs"], JOB, phase="pr-open", kind="POLICY", pr=7, asked_at=ASKED,
             worktree=str(folder.parent.parent), pushed_head=old)
    path = folder / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {old}"))
    F.project_local(store.docs[JOB])
    store.docs[JOB]["asked_q"] = F.chat_qhash(F.chat_question({"id": JOB}))
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    note = folder.parent.parent / "review-note.md"
    note.write_text("Review the new commits.")
    args = ["--to", "review", "--note", str(note)]
    asked = prompts(monkeypatch)
    assert call(F.cmd_reopen, JOB, args) == 1
    parked = F.load(JOB)
    assert parked["pushed_head"] == new and parked["decision"]["head"] == old
    assert not parked.get("asked_q") and not F.question_id(parked)
    assert not store.notes and not store.removed and not parked.get("reopens")
    assert call(F.cmd_escalate, JOB, "POLICY") == 1
    assert F.load(JOB) == parked and not store.notes and not store.removed
    assert call(F.cmd_reopen, JOB, args) == 0
    current = F.load(JOB)
    assert len(asked) == 2 and old in " ".join(asked[0]) and new in " ".join(asked[1])
    assert current["phase"] == "review" and current["decision"] is None
    # A real reopen clears the prior verdict. A fresh decision is still usable.
    path.write_text(f"ESCALATE\nKIND: POLICY\nHEAD: {new}\n\n## For the human\nReview checks?\n")
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    assert len(store.notes["GOO-1"]) == 1 and len(asked) == 2


@pytest.mark.parametrize("state", ["local", "shared", "both", "receipt"])
def test_moved_recorded_head(chat, monkeypatch, capsys, state):
    """A matching question hash cannot replace a decision for the current PR revision."""
    store = chat["store"]
    old, new = "a" * 40, "b" * 40
    d = store.docs[JOB]
    d.update(pr=7, pushed_head=new, escalated_stage="review")
    path = chat["jobs"] / JOB / "decision.md"
    if state != "shared":
        path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {old}"))
    if state != "local":
        d["decision"] = {"verdict": "ESCALATE", "kind": "POLICY", "head": old}
    if state == "receipt":
        d["answered"] = {"scope": F.answer_scope(d), "at": LATER}
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    before = F.load(JOB)
    text = digest(chat, monkeypatch, capsys)
    assert "PR revision" in text and "WAITING ON HUMAN: 0" in text and "May CI" not in text
    assert not F.current_answer(before) and not F.missing_question(before, [])
    assert call(F.cmd_ask_marker, JOB) == 1 and call(F.post_question, before) == 1
    assert not F.collect_answers(before)["answers"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 1
    assert F.load(JOB) == before and not store.notes and not store.removed


@pytest.mark.parametrize("state", ["recorded", "legacy", "different"])
def test_legacy_local_rework(chat, monkeypatch, capsys, state):
    """Verify an earlier local decision before requesting an owner intervention."""
    old, local = "a" * 40, "b" * 40
    store = chat["store"]
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {local}"))
    d = make_job(chat["jobs"], JOB, phase="escalated", kind="POLICY", escalated_stage="review",
                 pr=7, pushed_head=old, escalated_at=ASKED, worktree=str(chat["jobs"].parent),
                 asked_q=F.chat_qhash(F.chat_question({"id": JOB})))
    F.project_local(store.docs[JOB])
    prior = {"id": F.question_id(d), "body": F.question_body(d), "createdAt": ASKED, "user": LINEAR_ME}
    rows = store.notes["GOO-1"] = [prior, reply(prior, "earlier", PRIVATE, LATER)]
    if state == "legacy":
        store.docs[JOB].pop("asked_q")
    tip = "c" * 40 if state == "different" else local
    monkeypatch.setattr(F, "remote_head", lambda d: old)
    monkeypatch.setattr(F, "head", lambda d: tip)
    monkeypatch.setattr(F, "is_ancestor", lambda a, b, wt: (a, b) == (old, tip))
    monkeypatch.setattr(F, "git", lambda *a, **kw: git_tip(tip, a))
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    text = digest(chat, monkeypatch, capsys)
    if state == "different":
        assert "PR revision" in text and "F escalate" not in text and "WAITING ON HUMAN: 0" in text
        assert call(F.cmd_escalate, JOB, "POLICY") == 1
        assert "F escalate" not in digest(chat, monkeypatch, capsys)
        assert len(rows) == 2 and not store.removed
        return
    assert f"F escalate {JOB} POLICY" in text and "WAITING ON HUMAN: 0" in text
    assert not F.collect_answers(F.load(JOB))["answers"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    fresh = F.load(JOB)
    assert fresh["asked_q"] and fresh["asked_local"] == {"pushed": old, "head": local}
    assert len(rows) == 3 and prior["id"] != rows[-1]["id"] == F.question_id(fresh)
    assert not F.collect_answers(fresh)["answers"]
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    assert len(rows) == 3 and not store.removed


@pytest.mark.parametrize("state", ["published", "named", "legacy", "unbound", "absent", "legacy-absent",
                         "restored", "nested", "symlink", "moved-nested", "moved-symlink",
                         "vanished", "vanished-legacy", "vanished-local", "alias", "alias-fallback",
                         "fallback-folder", "fallback-branch", "fallback-valid",
                         "recorded-folder", "recorded-branch", "recorded-detached", "recorded-valid",
                         "pr-clone", "pr-linked", "push-retry",
                         "push-retry-local", "push-retry-first", "push-retry-absent",
                         "push-retry-changed", "push-retry-remote", "push-retry-existing",
                         "push-retry-busy", "push-retry-rework", "push-retry-fallback",
                         "push-retry-explicit", "push-retry-foreign", "push-retry-dirty", "push-retry-pr-dirty",
                         "branch-in-use", "branch-released", "stale-registration",
                         "list-failed", "list-partial", "repo-missing", "bisect", "rebase", "gone-rebase", "unrelated-detached"])
def test_legacy_pruned_branch(chat, monkeypatch, capsys, tmp_path, state):
    """A missing directory does not erase a surviving job branch or authorize unpublished commits."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F.CTX, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    first_push = state.startswith("push-retry-") and state not in ("push-retry-local", "push-retry-pr-dirty")
    if state in ("rebase", "gone-rebase"):
        (repo / "README").write_text("other\n")
        sh("git", "commit", "-qam", "other change", cwd=repo)
    if not first_push:
        sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    published = sh("git", "rev-parse", "HEAD", cwd=repo)
    if first_push or state in ("named", "unbound", "restored", "vanished-local", "push-retry-local"):
        sh("git", "commit", "-qm", "Local rework", "--allow-empty", cwd=repo)
    tip = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "switch", "-q", "develop", cwd=repo)
    if state in ("absent", "legacy-absent"):
        sh("git", "branch", "-m", "factory/j", "other-work", cwd=repo)
    wt = F.CTX.WORKTREES / f"factory-{JOB}"
    if state.endswith("nested"):
        wt = repo / "ordinary-folder"
        wt.mkdir()
    if state.endswith("symlink"):
        wt.parent.mkdir()
        wt.symlink_to(repo, target_is_directory=True)
    store = chat["store"]
    make_job(chat["jobs"], JOB, phase="review", pr=7, branch="factory/j",
             pushed_head="a" * 40 if state.startswith("moved-") else published, worktree=str(wt))
    if state in ("legacy", "legacy-absent"):
        store.docs[JOB].update(phase="escalated", escalated_stage="review", kind="POLICY", escalated_at=ASKED)
    if state in ("named", "vanished-local", "push-retry-local"):
        path = chat["jobs"] / JOB / "decision.md"
        path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {tip}"))
    if state.startswith("push-retry"):
        if first_push:
            store.docs[JOB].update(pr=None, pushed_head=None)
        store.docs[JOB].update(phase="approve", retry_push={"head": tip, "round": 1})
        path = chat["jobs"] / JOB / "decision.md"
        path.write_text(path.read_text().replace("KIND: POLICY", "KIND: DEFECT"))
    if state in ("pr-clone", "pr-linked"):
        wt = tmp_path / "custom"
        F.write_local(dict(F.load(JOB), worktree=str(wt)))
        if state == "pr-clone":
            sh("git", "clone", "-q", "-b", "factory/j", str(repo), str(wt), cwd=tmp_path)
            assert sh("git", "rev-parse", "HEAD", cwd=wt) == published
            if REAL_REWORK_TIP:
                assert REAL_REWORK_TIP(F.load(JOB)) is None
            assert call(F.cmd_escalate, JOB, "POLICY") == 1
            assert not store.notes and not F.load(JOB).get("asked_q")
            wt.rename(tmp_path / "other-clone")
        sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
        if REAL_REWORK_TIP:
            assert REAL_REWORK_TIP(F.load(JOB)) == published
    result = call(F.cmd_escalate, JOB, "DEFECT" if state.startswith("push-retry") else "POLICY")
    if state.endswith(("nested", "symlink")):
        assert result == 1 and not store.notes and not F.load(JOB).get("asked_q")
        return
    assert wt.exists() == (state in ("pr-clone", "pr-linked"))
    if state == "restored":
        assert result == 1 and not store.notes and not F.load(JOB).get("asked_q")
        path = chat["jobs"] / JOB / "decision.md"
        path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {tip}"))
        F.project_local(store.docs[JOB])
        text = digest(chat, monkeypatch, capsys)
        assert f"F escalate {JOB} POLICY" in text and "WAITING ON HUMAN: 0" in text
        assert not F.missing_question(F.load(JOB), [])
        result = call(F.cmd_escalate, JOB, "POLICY")
    if state in ("unbound", "absent", "legacy-absent"):
        assert result == 1 and not store.notes and not F.load(JOB).get("asked_q")
        if state != "unbound":
            text = digest(chat, monkeypatch, capsys)
            assert "local job branch" in text and "F escalate" not in text and "WAITING ON HUMAN: 0" in text
        return
    assert result == 0
    rows = store.notes["GOO-1"]
    root, = rows
    answer = "retry" if state.startswith("push-retry") and state != "push-retry-rework" else CORRECTION
    rows.append(reply(root, "one", answer, "2099-12-04T12:04:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    assert wt.exists() == (state in ("pr-clone", "pr-linked"))
    if state == "push-retry-rework":
        saved = F.load(JOB)
        assert not saved["retry_push"].get("answer_sha")
        sh("git", "branch", "-m", "factory/j", "held", cwd=repo)
        text = digest(chat, monkeypatch, capsys)
        assert "local job branch" in text and "answer recorded" not in text
        assert call(F.cmd_reopen, JOB, []) == 1 and F.load(JOB) == saved
        assert not wt.exists() and len(rows) == 2 and not store.removed
        sh("git", "branch", "-m", "held", "factory/j", cwd=repo)
        assert call(F.cmd_reopen, JOB, []) == 0
        done = F.load(JOB)
        assert done["phase"] == "build" and F.head(done) == tip
        assert len(rows) == 3 and len(store.removed) == 1
        return
    if state.startswith("push-retry"):
        saved = F.load(JOB)
        assert saved["retry_push"]["answer_sha"] == saved["answered"]["sha"]
        if state == "push-retry-local":
            assert saved["pushed_head"] == published != tip
        if state == "push-retry-foreign":
            # Same branch and commit, different repository at the fallback path.
            F.write_local(dict(saved, worktree=str(tmp_path / "previous")))
            saved = F.load(JOB)
            sh("git", "clone", "-q", "-b", "factory/j", str(repo), str(wt), cwd=tmp_path)
            assert sh("git", "rev-parse", "HEAD", cwd=wt) == tip
            text = digest(chat, monkeypatch, capsys)
            assert call(F.cmd_reopen, JOB, []) == 1 and F.load(JOB) == saved
            assert "worktree" in text and "answer recorded" not in text and not store.removed and len(rows) == 2
            wt.rename(tmp_path / "other-clone")
        if state == "push-retry-busy":
            other = tmp_path / "busy"
            sh("git", "worktree", "add", "-q", str(other), "factory/j", cwd=repo)
            text = digest(chat, monkeypatch, capsys)
            assert "another worktree" in text and "answer recorded" not in text
            assert call(F.cmd_reopen, JOB, []) == 1 and F.load(JOB) == saved
            assert len(rows) == 2 and not store.removed and not wt.exists()
            sh("git", "worktree", "remove", str(other), cwd=repo)
        explicit = state in ("push-retry-explicit", "push-retry-dirty", "push-retry-pr-dirty")
        args = ["--to", "approve"] if explicit else []
        if state in ("push-retry-dirty", "push-retry-pr-dirty"):
            sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
            (wt / "local").write_text("keep")
            note = tmp_path / "owner-note"
            note.write_text(PRIVATE)
            with monkeypatch.context() as m:
                seen = prompts(m)
                assert call(F.cmd_reopen, JOB, args + ["--note", str(note)]) == 1
                assert not seen and F.load(JOB) == saved
            assert call(F.cmd_reopen, JOB, args.copy()) == 1
            assert F.load(JOB) == saved and len(rows) == 2 and not store.removed
            assert (wt / "local").read_text() == "keep"
            (wt / "local").unlink()
            with monkeypatch.context() as m:
                seen = prompts(m)
                m.setattr(F, "_owner_authenticate", lambda lines: seen.append(lines) or False)
                assert call(F.cmd_reopen, JOB, args + ["--note", str(note)]) == 1
                assert len(seen) == 1 and tip in " ".join(seen[0]) and F.load(JOB) == saved
        if state in ("push-retry-remote", "push-retry-existing", "push-retry-explicit"):
            if state == "push-retry-existing":
                sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
            sh("git", "switch", "-qc", "different-tip", tip, cwd=repo)
            sh("git", "commit", "-qm", "Another push", "--allow-empty", cwd=repo)
            sh("git", "push", "-q", "origin", "HEAD:factory/j", cwd=repo)
            attempts = [call(F.cmd_reopen, JOB, args.copy()) for _ in range(2)]
            assert attempts == [1, 1] and F.load(JOB) == saved
            assert sh("git", "rev-parse", "factory/j", cwd=repo) == tip
            assert wt.exists() == (state == "push-retry-existing")
            assert len(rows) == 2 and not store.removed
            sh("git", "push", "-q", "origin", "--delete", "factory/j", cwd=repo)
        if state in ("push-retry-absent", "push-retry-changed", "push-retry-fallback"):
            sh("git", "branch", "-m", "factory/j", "held", cwd=repo)
            if state != "push-retry-absent":
                sh("git", "branch", "factory/j", f"{tip}^", cwd=repo)
            if state == "push-retry-fallback":
                F.write_local(dict(saved, worktree=str(tmp_path / "previous")))
                saved = F.load(JOB)
                sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
            text = digest(chat, monkeypatch, capsys)
            assert call(F.cmd_reopen, JOB, []) == 1 and F.load(JOB) == saved
            assert not store.removed and len(rows) == 2
            assert "local job branch" in text and "answer recorded" not in text and "WAITING ON HUMAN: 0" in text
            if state == "push-retry-fallback":
                assert sh("git", "rev-parse", "HEAD", cwd=wt) == published
                sh("git", "worktree", "remove", str(wt), cwd=repo)
            assert not wt.exists()
            if state != "push-retry-absent":
                sh("git", "branch", "-m", "factory/j", "behind", cwd=repo)
            sh("git", "branch", "-m", "held", "factory/j", cwd=repo)
        assert call(F.cmd_reopen, JOB, args) == 0
        done = F.load(JOB)
        assert done["phase"] == "approve" and not done.get("retry_push") and F.head(done) == tip
        assert len(rows) == 3 and len(store.removed) == 1
        return
    if state == "repo-missing":
        monkeypatch.setattr(F.CTX, "REPO", tmp_path / "missing")
        text = digest(chat, monkeypatch, capsys)
        assert "worktree" in text and "answer recorded" not in text and "WAITING ON HUMAN: 0" in text
        before = F.load(JOB)
        assert call(F.cmd_reopen, JOB, []) == 1
        assert F.load(JOB) == before and not store.removed and len(rows) == 2 and not wt.exists()
        monkeypatch.setattr(F.CTX, "REPO", repo)
    if state in ("list-failed", "list-partial"):
        real_git = F._git_run

        def failed_listing(args, *a, **kw):
            result = real_git(args, *a, **kw)
            if tuple(args[:2]) == ("worktree", "list"):
                result.returncode = 1
                if state == "list-failed":
                    result.stdout = ""
            return result

        monkeypatch.setattr(F, "_git_run", failed_listing)
    if state == "unrelated-detached":
        sh("git", "worktree", "add", "-q", "--detach", str(tmp_path / "other"), published, cwd=repo)
    if state in ("branch-in-use", "branch-released", "stale-registration", "bisect", "rebase", "gone-rebase"):
        import shutil
        import subprocess

        other = tmp_path / "different-checkout"
        sh("git", "worktree", "add", "-q", str(other), "factory/j", cwd=repo)
        if state == "bisect":
            sh("git", "bisect", "start", cwd=other)
            sh("git", "checkout", "-q", "--detach", "HEAD", cwd=other)
        if state in ("rebase", "gone-rebase"):
            (repo / "README").write_text("base\n")
            sh("git", "commit", "-qam", "base change", cwd=repo)
            result = subprocess.run(["git", "rebase", "develop"], cwd=other, capture_output=True)
            assert result.returncode == 1
        if state in ("bisect", "rebase", "gone-rebase"):
            assert not sh("git", "branch", "--show-current", cwd=other)
        if state == "gone-rebase":
            shutil.rmtree(other)
            sh("git", "worktree", "add", "-q", "--detach", str(tmp_path / "detached"), published, cwd=repo)
            assert "prunable" in sh("git", "worktree", "list", "--porcelain", cwd=repo)
        if state == "branch-released":
            saved = F.load(JOB)
            assert call(F.cmd_reopen, JOB, []) == 1
            assert F.load(JOB) == saved and not wt.exists() and not store.removed
            sh("git", "worktree", "remove", str(other), cwd=repo)
        if state == "stale-registration":
            shutil.rmtree(other)  # Simulate a stale Git registration in the disposable repo.
    if state in ("list-failed", "list-partial", "branch-in-use", "bisect", "rebase"):
        text = digest(chat, monkeypatch, capsys)
        assert call(F.cmd_defer_answer, JOB) == 0
        seen = prompts(monkeypatch)
        saved = F.load(JOB)
        code = call(F.cmd_reopen, JOB, [])
        assert not seen and code == 1 and F.load(JOB) == saved
        assert "worktree" in capsys.readouterr().err
        assert "worktree" in text and "answer recorded" not in text
        if not state.startswith("list-"):
            assert "another worktree" in text
            assert sh("git", "rev-parse", "factory/j", cwd=repo) == tip
        assert not wt.exists() and len(rows) == 2 and not store.removed
        return
    if state.startswith(("fallback-", "recorded-")):
        if state.startswith("fallback-"):
            F.write_local(dict(F.load(JOB), worktree=str(tmp_path / "absent")))
        if state.endswith("folder"):
            wt.mkdir(parents=True)
        elif state.endswith("detached"):
            sh("git", "worktree", "add", "-q", "--detach", str(wt), published, cwd=repo)
        else:
            branch = "factory/j" if state.endswith("valid") else "other-job"
            if branch != "factory/j":
                sh("git", "branch", branch, published, cwd=repo)
            sh("git", "worktree", "add", "-q", str(wt), branch, cwd=repo)
        if not state.endswith("valid"):
            text = digest(chat, monkeypatch, capsys)
            assert call(F.cmd_defer_answer, JOB) == 0
            seen = prompts(monkeypatch)
            saved = F.load(JOB)
            assert call(F.cmd_reopen, JOB, []) == 1
            assert F.load(JOB) == saved and len(rows) == 2 and not store.removed
            assert not seen and "worktree" in text and "answer recorded" not in text
            assert "parked" in text and "settle it by hand" not in text
            if state.endswith("branch"):
                assert "other-job" in text
            if state.endswith("detached"):
                assert "detached" in text
            return
        assert "answer recorded" in digest(chat, monkeypatch, capsys)
    if state.startswith("alias"):
        # A saved decision cannot move a checkout reached through an alias,
        # even when the published branch has advanced since the answer.
        actual = tmp_path / "other-checkout"
        sh("git", "worktree", "add", "-q", str(actual), "factory/j", cwd=repo)
        wt.parent.mkdir(exist_ok=True)
        wt.symlink_to(actual, target_is_directory=True)
        if state == "alias-fallback":
            F.write_local(dict(F.load(JOB), worktree=str(tmp_path / "absent")))
        sh("git", "switch", "-q", "-c", "new-published", published, cwd=repo)
        sh("git", "commit", "-qm", "New PR revision", "--allow-empty", cwd=repo)
        sh("git", "push", "-q", "origin", "HEAD:factory/j", cwd=repo)
        saved = F.load(JOB)
        assert "symlink" in digest(chat, monkeypatch, capsys)
        capsys.readouterr()
        assert call(F.cmd_reopen, JOB, []) == 1
        assert "symlink" in capsys.readouterr().err
        assert sh("git", "rev-parse", "HEAD", cwd=actual) == tip
        assert F.load(JOB) == saved and len(rows) == 2 and not store.removed
        return
    if state.startswith("vanished"):
        if state == "vanished-legacy":
            store.docs[JOB].pop("asked_local", None)
        saved = F.load(JOB)
        sh("git", "branch", "-m", "factory/j", "retained", cwd=repo)
        assert call(F.cmd_reopen, JOB, []) == 1
        assert not wt.exists() and not sh("git", "branch", "--list", "factory/j", cwd=repo)
        assert F.load(JOB) == saved and len(rows) == 2 and not store.removed
        sh("git", "branch", "-m", "retained", "factory/j", cwd=repo)
    assert call(F.cmd_reopen, JOB, []) == 0
    assert F.head(F.load(JOB)) == tip and wt.is_dir()
    assert len(rows) == 3 and len(store.removed) == 1


@pytest.mark.parametrize("state", ["alias", "missing-alias", "plain", "wrong-branch", "foreign", "other-clone", "relocated"])
def test_first_push_checkout(chat, monkeypatch, capsys, tmp_path, state):
    """A retry cannot borrow a checkout. It remains valid after the reviewed branch returns."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(tmp_path / "origin.git")
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F.CTX, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    sh("git", "commit", "--allow-empty", "-qm", "Reviewed local work", cwd=repo)
    tip = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "switch", "-q", "develop", cwd=repo)
    wt = F.CTX.WORKTREES / f"factory-{JOB}"
    store = chat["store"]
    make_job(chat["jobs"], JOB, phase="approve", pr=None, branch="factory/j", pushed_head=None,
             worktree=str(wt), retry_push={"head": tip, "round": 1})
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", "KIND: DEFECT"))
    assert call(F.cmd_escalate, JOB, "DEFECT") == 0
    rows = store.notes["GOO-1"]
    root, = rows
    rows.append(reply(root, "one", "retry", "2099-12-04T12:04:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    saved = F.load(JOB)
    assert saved["retry_push"]["answer_sha"] == saved["answered"]["sha"]
    other = tmp_path / "other"
    if state in ("other-clone", "relocated"):
        wt = tmp_path / "relocated"
        F.write_local(dict(saved, worktree=str(wt)))
        saved = F.load(JOB)
        if state == "relocated":
            sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
            assert call(F.cmd_reopen, JOB, []) == 0
            done = F.load(JOB)
            assert F.head(done) == tip and done["phase"] == "approve" and done["worktree"] == str(wt)
            assert len(rows) == 3 and len(store.removed) == 1
            return
    wt.parent.mkdir(exist_ok=True)
    if state in ("foreign", "other-clone"):
        sh("git", "clone", "-q", "-b", "factory/j", str(repo), str(wt), cwd=tmp_path)
    elif state == "wrong-branch":
        sh("git", "worktree", "add", "-q", "-b", "different", str(wt), tip, cwd=repo)
    elif state == "plain":
        wt.mkdir()
    else:
        if state == "alias":
            sh("git", "worktree", "add", "-q", str(other), "factory/j", cwd=repo)
        wt.symlink_to(other, target_is_directory=True)
    text = digest(chat, monkeypatch, capsys)
    assert call(F.cmd_reopen, JOB, []) == 1
    assert "worktree" in text and "answer recorded" not in text and "WAITING ON HUMAN: 0" in text
    assert saved == F.load(JOB) and not store.removed and len(rows) == 2
    assert sh("git", "rev-parse", "factory/j", cwd=repo) == tip
    if state in ("foreign", "other-clone"):
        assert sh("git", "rev-parse", "HEAD", cwd=wt) == tip
        wt.rename(other)
    elif state == "wrong-branch":
        assert sh("git", "branch", "--show-current", cwd=wt) == "different"
        sh("git", "worktree", "remove", str(wt), cwd=repo)
    elif state == "plain":
        wt.rmdir()
    else:
        assert wt.is_symlink()
        wt.unlink()
        if state == "alias":
            assert sh("git", "rev-parse", "HEAD", cwd=other) == tip
            sh("git", "worktree", "remove", str(other), cwd=repo)
    assert call(F.cmd_reopen, JOB, []) == 0
    done = F.load(JOB)
    assert F.head(done) == tip and done["phase"] == "approve"
    assert len(rows) == 3 and len(store.removed) == 1


@pytest.mark.parametrize("state", ["behind", "behind-pruned", "behind-retry", "behind-pruned-retry",
                                   "edited-branch", "null-branch", "git-dir", "bare"])
def test_checkout_before_reopen(chat, monkeypatch, capsys, tmp_path, state):
    """Setup must not hide a checkout mismatch or send a plain retry into a new build."""
    from test_factory import REAL_ENSURE, git_repo, sh

    repo = git_repo(tmp_path)
    origin = tmp_path / "origin.git"
    assert sh("git", "remote", "get-url", "origin", cwd=repo) == str(origin)
    monkeypatch.setattr(F.CTX, "REPO", repo)
    monkeypatch.setattr(F.CTX, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "ensure_worktree", REAL_ENSURE)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    base = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "commit", "-qm", "Reviewed work", "--allow-empty", cwd=repo)
    sh("git", "push", "-q", "origin", "factory/j", cwd=repo)
    tip = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "switch", "-q", "develop", cwd=repo)
    wt = F.CTX.WORKTREES / f"factory-{JOB}"
    sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
    retry = state.endswith("retry")
    kind = "DEFECT" if retry else "POLICY"
    make_job(chat["jobs"], JOB, phase="approve" if retry else "review", pr=7,
             branch="factory/j", pushed_head=tip, worktree=str(wt))
    path = chat["jobs"] / JOB / "decision.md"
    store = chat["store"]
    if retry:
        store.docs[JOB]["retry_push"] = {"head": tip, "round": 1}
        path.write_text(path.read_text().replace("KIND: POLICY", "KIND: DEFECT"))
    assert call(F.cmd_escalate, JOB, kind) == 0
    rows = store.notes["GOO-1"]
    root, = rows
    rows.append(reply(root, "one", "retry" if retry else CORRECTION, "2099-12-04T12:04:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    if state.startswith("behind"):
        sh("git", "worktree", "remove", str(wt), cwd=repo)
        sh("git", "branch", "-f", "factory/j", base, cwd=repo)
        if "pruned" not in state:
            sh("git", "worktree", "add", "-q", str(wt), "factory/j", cwd=repo)
        before = F.load(JOB)
        assert call(F.cmd_reopen, JOB, []) == 1 and F.load(JOB) == before
        assert sh("git", "rev-parse", "factory/j", cwd=repo) == base
        assert len(rows) == 2 and not store.removed
        if "pruned" not in state:
            sh("git", "worktree", "remove", str(wt), cwd=repo)
        else:
            assert not wt.exists()
        sh("git", "branch", "-f", "factory/j", tip, cwd=repo)
        assert call(F.cmd_reopen, JOB, []) == 0
        done = F.load(JOB)
        assert done["phase"] == ("approve" if retry else "build") and F.head(done) == tip
        assert len(rows) == 3 and len(store.removed) == 1
    elif state.endswith("-branch"):
        sh("git", "switch", "-q", "-c", "other-job", cwd=wt)
        if state == "null-branch":
            store.docs[JOB]["asked_local"] = None
        else:
            path.write_text(path.read_text().replace("May CI skip", "Should CI run"))
            assert F.question_changed(F.load(JOB))
        text = digest(chat, monkeypatch, capsys)
        assert "other-job" in text and "F escalate" not in text and "WAITING ON HUMAN: 0" in text
    else:
        sh("git", "worktree", "remove", str(wt), cwd=repo)
        if state == "git-dir":
            sh("git", "switch", "-q", "factory/j", cwd=repo)
            wrong = repo / ".git"
        else:
            sh("git", "symbolic-ref", "HEAD", "refs/heads/factory/j", cwd=origin)
            wrong = origin
        F.write_local(dict(F.load(JOB), worktree=str(wrong)))
        text = digest(chat, monkeypatch, capsys)
        assert call(F.cmd_defer_answer, JOB) == 0
        before = F.load(JOB)
        seen = prompts(monkeypatch)
        assert call(F.cmd_reopen, JOB, []) == 1 and F.load(JOB) == before
        assert not seen and not store.removed and len(rows) == 2
        assert "worktree" in text and "answer recorded" not in text


@pytest.mark.parametrize("state", ["recorded", "legacy", "changed", "missing"])
def test_legacy_unnamed_rework(chat, monkeypatch, capsys, state):
    """A former ask without a local record cannot authorize unpublished work."""
    old, local = "a" * 40, "b" * 40
    store = chat["store"]
    make_job(chat["jobs"], JOB, phase="escalated", kind="POLICY", escalated_stage="review",
             pr=7, pushed_head=old, escalated_at=ASKED, worktree=str(chat["jobs"].parent))
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, "linear", stage="review")
    if state == "legacy":
        store.docs[JOB].pop("asked_q")
    if state == "changed":
        store.docs[JOB]["asked_q"] = F.chat_qhash("A previous question?")
    monkeypatch.setattr(F, "remote_head", lambda d: old)
    monkeypatch.setattr(F, "head", lambda d: local)
    monkeypatch.setattr(F, "is_ancestor", lambda *a: True)
    monkeypatch.setattr(F, "git", lambda cmd, *a, **kw: (
        (old if a[-1].startswith("refs/remotes/") else git_tip(local, a)) if cmd == "rev-parse" else ""))
    before = F.load(JOB)
    text = digest(chat, monkeypatch, capsys)
    if state == "missing":
        monkeypatch.setattr(F, "local_rework_tip", lambda d: None, raising=False)
        text = digest(chat, monkeypatch, capsys)
        assert "local job branch" in text and "answer recorded" not in text
        assert call(F.cmd_ask_marker, JOB) == 1
    else:
        assert "local rework" in text
    assert "F escalate" not in text and "WAITING ON HUMAN: 0" in text
    assert not F.collect_answers(before)["answers"]
    assert call(F.cmd_reopen, JOB, []) == 1
    assert F.load(JOB) == before and not store.removed and len(rows) == 2


@pytest.mark.parametrize("state", ["invalid", "head", "unanswered", "missing", "pr-open", "unclassified", "legacy-missing"])
def test_remote_invalid_decision(chat, monkeypatch, capsys, state):
    """A remote receipt is not actionable status when its own job contradicts it."""
    d = chat["store"].docs[JOB]
    d.update(home="other-mac", pr=7, pushed_head="a" * 40, kind="DEFECT")
    if state in ("invalid", "head"):
        d["answered"] = {"scope": F.answer_scope(d), "at": LATER}
    if state == "pr-open":
        d.update(phase="pr-open", asked_at=ASKED)
        d.pop("kind")
        d.pop("escalated_at")
    if state in ("unclassified", "legacy-missing"):
        d.pop("kind")
    if state == "legacy-missing":
        d.pop("asked_q")
        (chat["jobs"] / JOB / "decision.md").unlink()
    d["decision"] = {"kind": "DEFECT", "head": "b" * 40} if state in ("head", "missing") else []
    text = digest(chat, monkeypatch, capsys)
    assert "answer recorded" not in text and "home Mac" in text and "WAITING ON HUMAN: 0" in text
    assert F.dialog_unavailable(F.load(JOB))


@pytest.mark.parametrize("state", ["ahead", "diverged", "drift", "fetch", "publish", "late", "unavailable",
                        "unspecified", "published", "headless", "missing", "renewed"])
def test_local_rework_head(chat, monkeypatch, capsys, state):
    """A local rework commit may lead the PR, but it must belong to this branch."""
    store = chat["store"]
    old, local = "a" * 40, "b" * 40
    if state in ("published", "headless"):
        local = old
    make_job(chat["jobs"], JOB, phase="review", pr=7, pushed_head=old,
             worktree=str(chat["jobs"].parent), decision=None)
    path = chat["jobs"] / JOB / "decision.md"
    if state == "missing":
        loc = F.read_local(JOB)
        loc["worktree"] = str(chat["jobs"] / "absent")
        F.local_path(JOB).write_text(json.dumps(loc))
    if state not in ("unspecified", "headless", "missing"):
        path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {local}"))
    monkeypatch.setattr(F, "remote_head", lambda d: old)
    monkeypatch.setattr(F, "head", lambda d: local)
    monkeypatch.setattr(F, "is_ancestor", lambda a, b, wt: state != "diverged" and (a, b) == (old, local))

    def git(cmd, *args, **kw):
        if cmd == "rev-parse":
            return old if args[-1].startswith("refs/remotes/") else git_tip(local, args)
        return ""

    monkeypatch.setattr(F, "git", git)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    code = call(F.cmd_escalate, JOB, "POLICY")
    parked = F.load(JOB)
    assert parked["phase"] == "escalated" and parked["pushed_head"] == old
    if state in ("diverged", "unspecified", "missing"):
        assert code == 1 and not parked.get("asked_q") and not store.notes
        assert not F.missing_question(parked, [])
        return
    assert code == 0 and F.dialog_consistent(parked)
    rows = store.notes["GOO-1"]
    root, = rows
    rows.append(reply(root, "new", CORRECTION, "2099-12-04T12:03:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    if state == "renewed":
        monkeypatch.setattr(F, "remote_head", lambda d: local)
        assert call(F.cmd_reopen, JOB, []) == 1
        fresh = F.load(JOB)
        assert fresh["pushed_head"] == local and fresh.get("asked_local") == {"head": local, "pushed": local}
        assert len(rows) == 3 and rows[-1]["id"] == F.question_id(fresh) != root["id"]
        rows.append(reply(rows[-1], "replacement", PRIVATE, "2099-12-04T12:04:00Z"))
        capsys.readouterr()
        assert answers(capsys)[1]["status"] == "saved"
    if state in ("published", "headless", "renewed"):
        before = F.load(JOB)
        with monkeypatch.context() as m:
            m.setattr(F, "head", lambda d: "c" * 40)
            m.setattr(F, "git", lambda *a, **kw: git_tip("c" * 40, a))
            assert "local rework changed" in (F.answer_processing(before) or "")
            assert call(F.cmd_reopen, JOB, []) == 1
        assert F.load(JOB) == before and not store.removed
    if state in ("late", "unavailable"):
        before = F.load(JOB)
        sync = F.sync_worktree

        def change_after_sync(d):
            result = sync(d)
            if state == "late":
                m.setattr(F, "git", lambda *a, **kw: git_tip("c" * 40, a))
            else:
                d["worktree"] = str(chat["jobs"] / "missing")
            return result

        with monkeypatch.context() as m:
            m.setattr(F, "sync_worktree", change_after_sync)
            assert call(F.cmd_reopen, JOB, []) == 1
        assert "local rework changed or is unavailable" in capsys.readouterr().err
        assert F.load(JOB) == before and not store.removed
    if state in ("drift", "fetch", "publish"):
        before = F.load(JOB)
        local_now = [old if state == "drift" else local]
        published_now = [old]

        def fetch(cmd, *args, **kw):
            if cmd == "rev-parse":
                if args[-1] == f"refs/heads/{before['branch']}" or "--symbolic-full-name" in args:
                    return git_tip(local_now[0], args)
                assert args[-1] == f"refs/remotes/origin/{before['branch']}"
                return published_now[0]
            assert cmd == "fetch"
            changed = published_now if state == "publish" else local_now
            changed[0] = "c" * 40
            return ""

        with monkeypatch.context() as m:
            m.setattr(F, "head", lambda d: local_now[0])
            m.setattr(F, "git", fetch)
            assert call(F.cmd_reopen, JOB, []) == (1 if state == "drift" else 5)
            if state != "drift":
                assert "changed during fetch" in capsys.readouterr().err
            if state != "publish":
                text = digest(chat, monkeypatch, capsys)
                assert "local rework changed" in text and "answer recorded" not in text
                assert not F.collect_answers(F.load(JOB))["answers"]
        assert call(F.cmd_set, JOB, ["asked_local=other"]) == 2
        assert "kept by the helper" in capsys.readouterr().err
        assert F.load(JOB) == before and not store.removed
    assert call(F.cmd_reopen, JOB, []) == 0
    assert F.load(JOB)["phase"] == "build" and len(store.removed) == 1
    assert "asked_local" not in F.load(JOB)


@pytest.mark.parametrize("state", ["moved", "gone"])
def test_moved_active_conflict(chat, monkeypatch, capsys, state):
    """A failed build still parks when a published branch cannot support a question."""
    store = chat["store"]
    old, new = "a" * 40, "b" * 40
    make_job(chat["jobs"], JOB, phase="build", pr=7, pushed_head=old,
             worktree=str(chat["jobs"].parent))
    store.tags["GOO-1"] = []
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", f"KIND: DEFECT\nHEAD: {old}"))
    remote = [None if state == "gone" else new]
    monkeypatch.setattr(F, "remote_head", lambda d: remote[0])
    monkeypatch.setattr(F, "head", lambda d: old)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    monkeypatch.setattr(F, "git", lambda *a, **kw: pytest.fail("unexpected checkout operation"))
    assert call(F.cmd_escalate, JOB, "DEFECT") == 1
    assert "parked" in capsys.readouterr().err
    d = F.load(JOB)
    assert d["phase"] == "escalated" and d["pushed_head"] == old and not d.get("lease")
    assert not d.get("asked_q") and "factory-escalated" in store.tags["GOO-1"]
    assert call(F.post_question, d) == 1 and not store.notes and not store.removed
    assert call(F.cmd_ask_marker, JOB) == 1 and not F.collect_answers(d)["answers"]
    text = digest(chat, monkeypatch, capsys)
    assert "Verify the PR revision" in text and "WAITING ON HUMAN: 0" in text
    assert not F.missing_question(d, []) and not F.question_id(d)
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    # A known conflict is unasked even in the relaxed shared fixture.
    monkeypatch.setattr(F, "ANSWER_NEEDS_ASKED_Q", False)
    assert F.question_changed(d)
    F.cmd_claimable(["GOO-1"])
    scan = json.loads(capsys.readouterr().out)
    assert not scan["resume"] and not scan.get("needs_question") and "GOO-1" in scan["taken"]
    assert call(F.cmd_escalate, JOB, "DEFECT") == 1 and F.load(JOB) == d
    # Once the published revision has been reconciled, offer the first
    # usable question without relying on a reply to an older one.
    remote[0] = old
    assert call(F.cmd_escalate, JOB, "DEFECT") == 0
    assert F.load(JOB)["asked_q"] and len(store.notes["GOO-1"]) == 1


@pytest.mark.parametrize("state", ["legacy", "empty", "saved", "unclassified", "held", "held-valid"])
def test_invalid_shared_decision(chat, monkeypatch, capsys, state):
    """Repair shared metadata, without directing the worker to rewrite a valid file."""
    d = chat["store"].docs[JOB]
    if state == "saved":
        submit(chat, monkeypatch, capsys, "linear")
        d = chat["store"].docs[JOB]
    else:
        d.pop("asked_q")
    d["decision"] = "bad" if state == "legacy" else []
    if state == "held-valid":
        d.pop("decision")
    if state in ("unclassified", "held", "held-valid"):
        d.pop("kind")
        (chat["jobs"] / JOB / "decision.md").unlink()
    if state.startswith("held"):
        d["hold"] = "paused"
    parked = F.load(JOB)
    text = digest(chat, monkeypatch, capsys)
    if state.startswith("held"):
        assert "on hold" in text and "WAITING ON HUMAN: 0" in text and "shared decision" not in text
        assert "on hold" in F.unblock_action(parked)
        return
    assert "shared decision" in text and "Restore" not in text and "WAITING ON HUMAN: 0" in text
    assert "recovery step" in F.unblock_action(parked)
    assert not F.dialog_consistent(parked) and not F.current_answer(parked)
    assert not F.collect_answers(parked)["answers"] and not F.missing_question(parked, [])
    assert call(F.cmd_ask_marker, JOB) == (2 if state == "unclassified" else 1)
    assert call(F.cmd_escalate, JOB, "POLICY") == 1
    assert F.load(JOB) == parked and not chat["store"].removed


@pytest.mark.parametrize("phase", ["escalated", "pr-open"])
def test_remote_legacy_receipt(chat, monkeypatch, capsys, phase):
    """The home Mac knew the decision kind when this question was answered."""
    d = chat["store"].docs[JOB]
    if phase == "pr-open":
        d.update(phase=phase, pr=7, asked_at=ASKED)
        d.pop("escalated_at")
    d.update(home="other-mac", kind="DEFECT")
    d["answered"] = {"scope": F.answer_scope(d), "at": LATER}
    d.pop("kind")
    (chat["jobs"] / JOB / "decision.md").unlink()
    reads = []
    with monkeypatch.context() as m:
        m.setattr(F, "chat_question", lambda doc: reads.append(doc["id"]))
        text = digest(chat, monkeypatch, capsys)
    assert not reads
    assert "answer recorded" in text and "WAITING ON HUMAN: 0" in text and "home Mac" in text
    assert not F.current_answer(F.load(JOB)) and F.dialog_unavailable(F.load(JOB))
    for key, value in (("kind", "POLICY"), ("kind", "SENSITIVE"), ("round", 5)):
        d[key] = value
        assert "answer recorded" not in digest(chat, monkeypatch, capsys)
        d.pop(key)


@pytest.mark.parametrize("state", ["approved", "legacy", "local-only", "held", "pending"])
def test_remote_pr_digest(chat, monkeypatch, capsys, state):
    """Neither an old hash nor a stale local copy creates a PR question on another Mac."""
    d = chat["store"].docs[JOB]
    d.update(home="other-mac", phase="pr-open", pr=7, pushed_head="a" * 40, asked_at=None,
             decision={"verdict": "APPROVE", "head": "b" * 40})
    d.pop("kind", None)
    d.pop("escalated_at", None)
    if state != "approved":
        d.pop("asked_q")
        d.pop("decision")
    if state == "held":
        d["hold"] = "paused"
    if state == "pending":
        d["asked_at"] = ASKED
    if state == "legacy":
        d["decision"] = {"kind": "DEFECT", "verdict": "ESCALATE"}
    text = digest(chat, monkeypatch, capsys)
    guidance = F.unblock_action(F.load(JOB))
    if state in ("legacy", "pending"):
        assert "home Mac" in text and "WAITING ON HUMAN: 0" in text
        assert "home Mac" in guidance
    else:
        assert "WAITING ON HUMAN: 0" in text and "FACTORY PROCESSING" not in text
        assert "answer" not in guidance


def test_remote_kind(chat, monkeypatch, capsys):
    """A local decision on another Mac cannot classify the remote PR."""
    d = chat["store"].docs[JOB]
    d.update(phase="pr-open", pr=7, home="other-mac", asked_at=ASKED)
    scope = F.answer_scope(d)
    for field in ("kind", "decision", "escalated_at"):
        d.pop(field, None)
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(path.read_text().replace("KIND: POLICY", "KIND: SENSITIVE"))
    text = digest(chat, monkeypatch, capsys)
    assert "home Mac" in text and "SENSITIVE" not in text
    d["answered"] = {"scope": scope, "at": LATER}
    assert "answer recorded" in digest(chat, monkeypatch, capsys)
    assert F.dialog_unavailable(F.load(JOB))


@pytest.mark.parametrize("state", ["gone", "invalid", "pruned", "legacy-invalid", "empty"])
def test_moved_first_refusal(chat, monkeypatch, capsys, state):
    """A first PR escalation must explain why the branch cannot be verified."""
    folder = chat["jobs"] / JOB
    store = chat["store"]
    old, new = "a" * 40, "b" * 40
    phase = "escalated" if state == "legacy-invalid" else "pr-open"
    invalid = {"invalid": "bad", "legacy-invalid": "bad", "empty": []}
    shared = invalid.get(state, {"verdict": "APPROVE", "head": old})
    make_job(chat["jobs"], JOB, phase=phase, pr=7, asked_at=None, kind="POLICY",
             escalated_at=ASKED if phase == "escalated" else None,
             worktree=str(folder.parent.parent / "absent" if state == "pruned" else folder.parent.parent),
             pushed_head=old, decision=shared)
    monkeypatch.setattr(F, "remote_head", lambda d: None if state == "gone" else new)
    if state != "pruned":
        monkeypatch.setattr(F, "head", lambda d: new)
    before = F.load(JOB)
    assert call(F.cmd_escalate, JOB, "POLICY") == 1
    err = capsys.readouterr().err
    assert "parked" in err and "F reopen" not in err and "refresh" not in err.lower()
    if state in invalid:
        assert "shared decision" in err
    assert F.load(JOB) == before and not store.removed and not store.posted and not store.notes


@pytest.mark.parametrize("phase", ["pr-open", "escalated"])
def test_changed_while_flagging(chat, monkeypatch, capsys, phase):
    """The branch and the flags take time. Neither can authorize a different question."""
    store = chat["store"]
    make_job(chat["jobs"], JOB, phase=phase, pr=7, kind="POLICY", pushed_head="a" * 40,
             worktree=str(chat["jobs"].parent), asked_at=ASKED, escalated_stage="build",
             escalated_at=ASKED if phase == "escalated" else None)
    path = chat["jobs"] / JOB / "decision.md"
    original = path.read_text()
    before = F.load(JOB)
    monkeypatch.setattr(F, "remote_head", lambda d: d["pushed_head"])
    monkeypatch.setattr(F, "local_rework_tip", lambda d: d["pushed_head"], raising=False)
    save_state = store.set_state

    def edit(*args):
        save_state(*args)
        path.write_text(original.replace("May CI skip", "Should CI run"))

    with monkeypatch.context() as m:
        m.setattr(store, "set_state", edit)
        assert call(F.cmd_escalate, JOB, "POLICY") == 1
        assert "changed" in capsys.readouterr().err
    assert F.load(JOB) == before and not store.notes and not store.removed
    path.write_text(original)
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    parked = F.load(JOB)
    assert parked["asked_q"] == F.chat_qhash(F.chat_question(parked))
    assert len(store.notes["GOO-1"]) == 1


@pytest.mark.parametrize("state", ["escalated", "pr-open", "old-local", "old-decision", "gone", "changed",
                                  "shared-old", "shared-new", "first", "build", "review", "local-edit"])
def test_moved_before_refresh(chat, monkeypatch, capsys, state):
    """Only ask on the revision now on the PR, without synchronizing a checkout."""
    old, new = "a" * 40, "b" * 40
    store = chat["store"]
    phase = "pr-open" if state in ("pr-open", "shared-old", "shared-new", "first") else "escalated"
    if state in ("build", "review"):
        phase = state
    make_job(chat["jobs"], JOB, phase=phase, pr=7, kind="POLICY", pushed_head=old,
             worktree=str(chat["jobs"].parent), asked_at=None if state == "first" else ASKED,
             escalated_stage="build",
             escalated_at=ASKED if phase == "escalated" else None,
             retry_push={"head": old, "round": 1})
    path = chat["jobs"] / JOB / "decision.md"
    question = path.read_text()
    if state in ("old-decision", "shared-old", "shared-new", "build", "review"):
        revision = old if state in ("shared-old", "old-decision") else new
        path.write_text(question.replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {revision}"))
        if state.startswith("shared-"):
            F.project_local(store.docs[JOB])
            assert store.docs[JOB]["decision"]["head"] == revision
    if state == "review":
        store.docs[JOB]["decision"] = None  # reopen clears the prior verdict
    if state == "first":
        store.docs[JOB]["decision"] = {"verdict": "APPROVE", "round": 1, "head": old}
        assert not F.waits_on_owner(F.load(JOB))
    remote = [None if state == "gone" else new]
    local = [old if state in ("old-local", "changed", "local-edit") else new]

    def published(d):
        if state == "changed" and remote[0] != local[0]:
            path.write_text(question.replace("May CI skip", "Should CI run"))
            local[0] = new
        return remote[0]

    def local_head(d):
        if state == "local-edit" and remote[0] != local[0]:
            path.write_text(question.replace("May CI skip", "Should CI run"))
            local[0] = new
        return local[0]

    monkeypatch.setattr(F, "remote_head", published)
    monkeypatch.setattr(F, "pr_head", lambda d: remote[0])
    monkeypatch.setattr(F, "head", local_head)

    def read_tip(*args, **kwargs):
        if args == ("rev-parse", "--path-format=absolute", "--git-common-dir"):
            return git_tip("", args)
        assert args[:4] == ("rev-parse", "--show-prefix", "--is-inside-work-tree", "HEAD")
        assert args[-2:] == ("--symbolic-full-name", "HEAD")
        return git_tip(local_head(d), args)

    monkeypatch.setattr(F, "git", read_tip)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    d = F.load(JOB)
    if state not in ("escalated", "pr-open", "shared-new", "build", "review"):
        assert call(F.cmd_escalate, JOB, "POLICY") == 1
        assert not store.notes and not store.removed and F.load(JOB) == d
        if state not in ("gone", "changed", "local-edit"):
            reason = capsys.readouterr().err
            assert "parked" in reason and "owner's terminal" in reason and "Do not reset" in reason
        # A separate authorized review reconciles the local and shared records.
        remote[0] = local[0] = new
        if state in ("shared-old", "first"):
            path.write_text(question.replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {new}"))
            F.project_local(store.docs[JOB])
        else:
            path.write_text(question)
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    parked = F.load(JOB)
    assert parked["pushed_head"] == new and not parked.get("retry_push")
    assert parked["rev"] == d["rev"] + 1 and parked["round"] == d["round"]
    rows = store.notes["GOO-1"]
    root, = rows
    assert root["id"] == F.question_id(parked)
    rows.append(reply(root, "new", CORRECTION, "2099-12-04T12:03:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    assert call(F.cmd_reopen, JOB, ["--to", "approve"]) == 0
    assert len([r for r in rows if not r.get("parentId")]) == 1
    assert len(store.removed) == 1


@pytest.mark.parametrize("state", ["normal", "restore", "github"])
def test_moved_flat_clock(chat, monkeypatch, capsys, state):
    """A remote timestamp ahead of this Mac can outlive the first ask."""
    old, new = "a" * 40, "b" * 40
    make_job(chat["jobs"], JOB, phase="escalated", kind="POLICY", escalated_at=ASKED,
             asked_q=F.chat_qhash(F.chat_question({"id": JOB})),
             pr=7, pushed_head=old, worktree=str(chat["jobs"].parent), escalated_stage="build")
    rows = chat["store"].notes["GOO-1"] = []
    github = []
    monkeypatch.setattr(F, "local_rework_tip", lambda d: old, raising=False)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": github})
    at = "2099-12-04T12:03:00Z"
    if state == "github":
        github.append(gh_comment("Owner: " + PRIVATE, at))
    else:
        rows.append(dict(id="flat", user=LINEAR_ME, body="Owner: " + PRIVATE, createdAt=at))
    assert answers(capsys)[1]["status"] == "saved"
    dec = chat["jobs"] / JOB / "decision.md"
    saved = dec.read_bytes()

    def move(d):
        if state == "restore":
            dec.write_bytes(saved.replace(b"May CI skip", b"Should CI run"))
        return new

    monkeypatch.setattr(F, "remote_head", move)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    assert call(F.cmd_reopen, JOB, []) == 1
    parked = F.load(JOB)
    assert parked["pushed_head"] == new and not F.current_answer(parked)
    if state == "restore":
        assert F.question_changed(parked) and len(rows) == 1
        dec.write_bytes(saved)
        assert not F.question_changed(parked)
    assert not F.has_new_reply(parked, rows, F.time.monotonic() + 10)
    capsys.readouterr()
    assert answers(capsys)[0] == 1
    if state == "restore":
        F.post_question(parked)
        monkeypatch.setattr(F, "remote_head", lambda d: new)
    # A bound reply on another clock should not have to wait for the skew.
    fresh = max(F.epoch(parked["escalated_at"]), F.epoch(rows[-1]["createdAt"])) + 1
    rows.append(reply(rows[-1], "fresh", CORRECTION,
                      dt.datetime.fromtimestamp(fresh, dt.timezone.utc).isoformat()))
    assert [a["body"] for a in answers(capsys)[1]["answers"]] == [CORRECTION]
    assert call(F.cmd_reopen, JOB, []) == 0


@pytest.mark.parametrize("at", [LATER, "2099-12-04T12:03:00Z"], ids=["normal", "ahead"])
def test_moved_optional_note(chat, monkeypatch, capsys, at):
    """A collected reply used as a rework note on an ordinary PR can also go stale."""
    old, new = "a" * 40, "b" * 40
    folder = chat["jobs"] / JOB
    (folder / "decision.md").write_text("APPROVE\n")
    make_job(chat["jobs"], JOB, phase="pr-open", pr=7, pushed_head=old,
             worktree=str(folder.parent.parent), created=ASKED, asked_at=None)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"createdAt": ASKED,
                                                   "comments": [gh_comment("Owner: " + PRIVATE, at)]})
    assert answers(capsys)[1]["status"] == "saved"
    assert not F.waits_on_owner(F.load(JOB))
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    args = ["--to", "build", "--note", str(folder / "answers.md")]
    assert call(F.cmd_reopen, JOB, args) == 1
    parked = F.load(JOB)
    assert parked["phase"] == "pr-open" and parked["pushed_head"] == new
    assert not F.current_answer(parked) and not F.waits_on_owner(parked)
    assert not chat["store"].posted
    capsys.readouterr()
    assert answers(capsys)[0] == 1
    assert call(F.cmd_reopen, JOB, args) == 1
    current_note = folder.parent.parent / "ci.md"
    current_note.write_text("Check the current lint failure.")
    assert call(F.cmd_reopen, JOB, [*args[:-1], str(current_note)]) == 0


@pytest.mark.parametrize("phase", ["pr-open", "blocked"])
def test_moved_ordinary_claim(chat, monkeypatch, capsys, phase):
    """A protected retry of ordinary rework has no question thread to require."""
    old, new = "a" * 40, "b" * 40
    folder = chat["jobs"] / JOB
    (folder / "decision.md").write_text("APPROVE\n")
    make_job(chat["jobs"], JOB, phase=phase, pr=7, pushed_head=old,
             worktree=str(folder.parent.parent), created=ASKED, asked_at=None)
    pr = [gh_comment("Owner: " + PRIVATE, LATER)]
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"createdAt": ASKED, "comments": pr})
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    note = folder.parent.parent / "ci.md"
    note.write_text("Check the new build result.")
    args = ["--to", "build", "--note", str(note)]
    with monkeypatch.context() as m:
        m.setattr(F, "par_mode", lambda: ("on", None, "2025-01-01"))
        m.setattr(F, "files_current", lambda d: False)
        assert call(F.cmd_reopen, JOB, args) == 1
        asked = prompts(m)
        assert call(F.cmd_reopen, JOB, args) == 1 and len(asked) == 1
    parked = F.load(JOB)
    assert parked["phase"] == phase and parked["pushed_head"] == new
    assert not F.waits_on_owner(parked) and not F.question_id(parked)
    capsys.readouterr()
    assert answers(capsys)[0] == 1
    pr.append(gh_comment("Owner: " + CORRECTION, "2099-12-04T12:03:00Z"))
    assert F.has_new_reply(parked, [], F.time.monotonic() + 10)
    code, report = answers(capsys)
    assert code == 0 and [r["body"] for r in report["answers"]] == ["Owner: " + CORRECTION]
    assert not chat["store"].posted and not chat["store"].removed


def test_moved_during_rewrite(chat, monkeypatch, capsys):
    """A rewrite during sync must not start a second ask on the old head."""
    old, new = "a" * 40, "b" * 40
    folder = chat["jobs"] / JOB
    dec = folder / "decision.md"
    make_job(chat["jobs"], JOB, phase="escalated", pr=7, kind="POLICY", pushed_head=old,
             worktree=str(folder.parent.parent), escalated_at=ASKED)
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, "linear", stage="build")
    before = F.load(JOB)

    def move(d):
        dec.write_text(dec.read_text().replace("May CI skip e2e on docs PRs?", "Which checks should run?"))
        return new

    monkeypatch.setattr(F, "remote_head", move)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    assert call(F.cmd_reopen, JOB, []) == 1
    parked = F.load(JOB)
    assert parked["pushed_head"] == new and parked["phase"] == "escalated"
    assert parked["rev"] == before["rev"] + 1 and not parked.get("reopens")
    assert not F.current_answer(parked) and F.question_changed(parked)
    assert not F.missing_question(parked, rows) and not chat["store"].removed
    assert len(rows) == 2 and "F escalate" in capsys.readouterr().err
    assert call(F.cmd_escalate, JOB, "POLICY") == 0
    assert len(rows) == 3 and rows[-1]["id"] == F.question_id(F.load(JOB))
    rows.append(reply(rows[-1], "fresh", CORRECTION, "2099-12-04T12:03:00Z"))
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    assert call(F.cmd_reopen, JOB, []) == 0 and len(chat["store"].removed) == 1


@pytest.mark.parametrize("posted", [False, True], ids=["failed", "uncertain"])
def test_moved_head_post_retry(chat, monkeypatch, capsys, posted):
    """A fresh thread can fail to post on a capped PR. Retry only the post."""
    store = chat["store"]
    old, new = "a" * 40, "b" * 40
    make_job(chat["jobs"], JOB, phase="pr-open", pr=7, pushed_head=old, asked_at=ASKED,
             worktree=str(chat["jobs"].parent), asked_q=F.chat_qhash(F.chat_question({"id": JOB})),
             round=3, max_rounds=3, provisional={"asked": ASKED}, kind="POLICY")
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, "linear", stage=None)
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    post = store.post_comment

    def interrupted(*args, **kwargs):
        if posted:
            post(*args, **kwargs)
        raise F.StoreError("thread delivery interrupted")

    with monkeypatch.context() as m:
        m.setattr(store, "post_comment", interrupted)
        assert call(F.cmd_reopen, JOB, ["--to", "build"]) == 4
    message = capsys.readouterr().err
    assert "PR moved" in message and f"F answers {JOB} --ask" in message
    parked = F.load(JOB)
    assert parked["phase"] == "pr-open" and parked["pushed_head"] == new
    assert parked["rev"] == 2 and not store.removed and not parked.get("reopens")
    assert not parked.get("answer_round") and not parked.get("reworked_heads")
    assert parked["round"] == parked["max_rounds"] == 3
    for _ in range(2):
        assert call(F.dispatch, ["answers", JOB, "--ask"]) == 0
    root, = [r for r in rows if r["id"] == F.question_id(parked)]
    assert store.docs[JOB]["rev"] == 2
    rows.append(reply(root, "fresh", CORRECTION, "2099-12-04T12:03:00Z"))
    capsys.readouterr()
    assert answers(capsys)[0] == 0
    assert call(F.cmd_reopen, JOB, ["--to", "build"]) == 0
    doc = store.docs[JOB]
    assert doc["round"] == 4 and doc["answer_round"] == 3 and doc["reworked_heads"] == [new]
    assert doc["rev"] == 4 and len(store.removed) == 1


@pytest.mark.parametrize("state", ["legacy", "resolving"])
def test_moved_approval_evidence(chat, monkeypatch, capsys, state):
    """A previously saved decision cannot settle an open question on the next head."""
    monkeypatch.setattr(F, "existing_worktree_problem", lambda *a: None, raising=False)
    old, new = "a" * 40, "b" * 40
    make_job(chat["jobs"], JOB, phase="escalated", pr=7, kind="POLICY", pushed_head=old,
             worktree=str(chat["jobs"].parent), escalated_at=ASKED,
             open_question={"asked": ASKED, "kind": "POLICY"})
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = submit(chat, monkeypatch, capsys, "linear", stage="review")
    d = chat["store"].docs[JOB]
    d["retry_push"] = {"head": old, "round": d["round"], "answer_sha": d["answered"]["sha"]}
    if state == "resolving":
        d["resolve"] = {"escalated_at": ASKED, "head": old}
    else:
        d.pop("asked_q")
    note = chat["jobs"].parent / "terminal.md"
    note.write_text(CORRECTION)
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    with monkeypatch.context() as m:
        as_owner(m)
        assert call(F.cmd_reopen, JOB, ["--to", "approve", "--note", str(note)]) == 1
    parked = F.load(JOB)
    assert parked["pushed_head"] == new and not F.owner_answered_after(parked, parked["open_question"])
    assert not parked.get("retry_push") and not parked.get("answered") and len(rows) == 2
    if state == "legacy":
        assert call(F.cmd_escalate, JOB, "POLICY") == 0
        assert F.load(JOB)["open_question"] == parked["open_question"]
    else:
        assert F.resolving(parked) and parked["resolve"]["head"] == old


@pytest.mark.parametrize("source", ["uncollected", "prompt", "ask"])
def test_moved_interrupted_delivery(chat, monkeypatch, capsys, source):
    """An unresolved waiver keeps its original time but old inputs cannot follow a changed PR."""
    # The synthetic PR checkout has no edits. Real dirty checkouts are covered above.
    git = F.git
    monkeypatch.setattr(F, "git", lambda *a, **kw: "" if a == ("status", "--porcelain") else git(*a, **kw))
    monkeypatch.setattr(F, "existing_worktree_problem", lambda *a: None, raising=False)
    old, new = "a" * 40, "b" * 40
    make_job(chat["jobs"], JOB, phase="escalated", pr=7, pushed_head=old, kind="POLICY",
             worktree=str(chat["jobs"].parent), escalated_at=ASKED, escalated_stage="review",
             asked_q=F.chat_qhash(F.chat_question({"id": JOB})),
             resolve={"escalated_at": ASKED, "head": old})
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
    rows = chat["store"].notes["GOO-1"] = []
    if source == "uncollected":
        rows.append(dict(id="old", body="Owner: " + PRIVATE, user=LINEAR_ME, createdAt=LATER))
    elif source == "prompt":
        text = f"owner: {JOB} {PRIVATE}"
        write_transcript(chat["tp"], [user_entry(text)])
        hook(monkeypatch, capsys, prompt_payload(text, str(chat["tp"])))
    else:
        result = {"questions": [ASK_Q], "answers": {Q1: "No"}}
        write_transcript(chat["tp"], ask_entries(ASK_Q, result))
        payload = ask_payload([ASK_Q], result["answers"], tid="toolu_9")
        payload["transcript_path"] = str(chat["tp"])
        hook(monkeypatch, capsys, payload)
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5) or call(F.cmd_chat_pending) == 0
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    note = chat["jobs"].parent / "terminal.md"
    note.write_text(CORRECTION)
    args = ["--to", "approve", "--note", str(note)]
    with monkeypatch.context() as m:
        as_owner(m)
        assert call(F.cmd_reopen, JOB, args) == 1
    d = F.load(JOB)
    assert F.resolving(d) and d["pushed_head"] == new and d["resolve"]["head"] == old
    assert not F.has_new_reply(d, rows, F.time.monotonic() + 5)
    assert call(F.cmd_chat_pending) == 1
    assert not F.collect_answers(d)["answers"]
    assert not chat["store"].posted and not chat["store"].removed
    assert call(F.cmd_reopen, JOB, args) == 1
    as_owner(monkeypatch)
    assert call(F.cmd_reopen, JOB, args) == 0


@pytest.mark.parametrize("kind", ["SENSITIVE", "resolving", "legacy", "rewrite"])
def test_moved_protected_head(chat, monkeypatch, capsys, kind):
    """A head change needs fresh authority, with a way to recover on the new head."""
    # The synthetic PR checkout has no edits. Real dirty checkouts are covered above.
    git = F.git
    monkeypatch.setattr(F, "git", lambda *a, **kw: "" if a == ("status", "--porcelain") else git(*a, **kw))
    monkeypatch.setattr(F, "existing_worktree_problem", lambda *a: None, raising=False)
    old, new = "a" * 40, "b" * 40
    store = chat["store"]
    dec = chat["jobs"] / JOB / "decision.md"
    if kind == "SENSITIVE":
        dec.write_text(dec.read_text().replace("KIND: POLICY", "KIND: SENSITIVE"))
    elif kind == "legacy":
        dec.unlink()  # only the shared kind and an owner's written decision remain
    make_job(chat["jobs"], JOB, phase="escalated", pr=7, round=1, pushed_head=old,
             kind="SENSITIVE" if kind == "SENSITIVE" else "POLICY", escalated_at=ASKED,
             resolve={"escalated_at": ASKED, "head": old} if kind == "resolving" else None,
             worktree=str(chat["jobs"].parent), escalated_stage="review")
    if kind != "legacy":
        store.docs[JOB]["asked_q"] = F.chat_qhash(F.chat_question({"id": JOB}))
    if kind == "rewrite":
        store.docs[JOB]["asked_q"] = F.chat_qhash("Which checks should run?")
    note = chat["jobs"].parent / "terminal.md"
    note.write_text(PRIVATE)
    args = ["--to", "approve", "--note", str(note)]
    monkeypatch.setattr(F, "remote_head", lambda d: new)
    monkeypatch.setattr(F, "head", lambda d: new)
    monkeypatch.setattr(F, "local_rework_tip", F.head, raising=False)
    prompts = []
    with monkeypatch.context() as m:
        as_owner(m)
        m.setattr(F, "_owner_authenticate", lambda lines: prompts.append(" ".join(lines)) or True)
        assert call(F.cmd_reopen, JOB, args) == 1
    parked = F.load(JOB)
    assert parked["phase"] == "escalated" and parked["pushed_head"] == new
    assert F.resolving(parked) == (kind == "resolving")
    if kind in ("legacy", "rewrite"):
        assert not parked.get("asked_local") and not parked.get("asked_q")
        assert not F.question_id(parked)
    if kind == "legacy":
        assert F.epoch(parked["escalated_at"]) > F.epoch(ASKED)
        assert not F.question_id(parked)
        # A restore preserving the original mtime cannot establish that
        # this is what the owner saw on the replacement head.
        dec.write_text("ESCALATE\nKIND: POLICY\n\n## For the human\nRestore checks?\n")
        os.utime(dec, (F.epoch(ASKED),) * 2)
        monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": []})
        store.notes["GOO-1"] = [dict(id="flat", body="Owner: " + PRIVATE,
                                      user=LINEAR_ME, createdAt="2099-12-04T12:03:00Z")]
        capsys.readouterr()
        code, result = answers(capsys)
        assert code == 1 and "F escalate" in result["reply_problem"]
        assert not F.current_answer(F.load(JOB))
        store.notes.clear()
    if kind == "rewrite":
        assert F.question_changed(parked) and not F.missing_question(parked, [])
        assert F.epoch(parked["escalated_at"]) > F.epoch(ASKED)
    assert not store.removed and not store.notes and not parked.get("reopens")
    assert call(F.cmd_reopen, JOB, args) == 1
    assert len(prompts) == 1 and old in prompts[0]
    if kind == "resolving":
        assert new in prompts[0] and "Synchronize only" in prompts[0]
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "_owner_authenticate", lambda lines: prompts.append(" ".join(lines)) or True)
    assert call(F.cmd_reopen, JOB, args) == 0
    assert len(prompts) == 2 and new in prompts[1]
    assert store.docs[JOB]["phase"] == "approve"


@pytest.mark.parametrize("channel,legacy", [
    pytest.param(ch, legacy, id=("legacy-" if legacy else "") + ch)
    for legacy in (False, True) for ch in CHANNELS])
def test_uncollectible_prompt(chat, monkeypatch, capsys, channel, legacy):
    """A collector refusal must precede any prompt, including a cached preflight."""
    store = chat["store"]
    if channel == "codex":
        setup_codex_choice(chat, monkeypatch)
    if legacy:
        store.docs[JOB].pop("asked_q")
    else:
        store.docs[JOB]["asked_q"] = F.chat_qhash("Which checks should run?")
    d = F.load(JOB)
    result = answers(capsys)[1]
    assert "F escalate" in result.get("reply_problem", "")
    assert not result.get("needs_question")
    if channel == "linear":
        assert call(F.post_question, d) == 1
        assert not F.missing_question(d, []) and not store.notes
        monkeypatch.setattr(F, "git", lambda *a, **k: "")
        capsys.readouterr()
        F.cmd_claimable(["GOO-1"])
        scan = json.loads(capsys.readouterr().out)
        assert not scan["resume"] and not scan.get("needs_question")
        assert "F escalate" in scan["taken"]["GOO-1"]
    elif channel == "claude":
        assert call(F.dispatch, ["ask-marker", JOB, "--question"]) == 1
        assert call(F.cmd_ask_marker, JOB) == 1
        assert "F escalate" in F.chat_dialog_problem(ASK_Q["question"], receipt={})
        local = F.read_local(JOB)
        local.pop("cache")
        F.local_path(JOB).write_text(json.dumps(local))
        assert "Refresh" in F.chat_dialog_problem(ASK_Q["question"], receipt={})
    else:
        forms = []
        result = F.codex_choice(JOB, SID, lambda form: forms.append(form) or {"action": "cancel"})
        assert not forms and result["status"] == "rejected" and "F escalate" in result["message"]
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 0" in text and "F escalate" in text
    assert store.docs[JOB]["rev"] == 0 and not store.removed


@pytest.mark.parametrize("state", ["claude", "codex", "undated-pr", "empty", "no-hash"])
def test_unavailable_document(chat, monkeypatch, capsys, state):
    """An unusable document needs a recovery step, never another interruption."""
    store = chat["store"]
    shared = store.docs[JOB]
    if state == "codex":
        setup_codex_choice(chat, monkeypatch)
    dec = chat["jobs"] / JOB / "decision.md"
    if state == "no-hash":
        shared.update(escalated_at=None, asked_q=None)
    elif state == "empty":
        dec.write_text("ESCALATE\nKIND: POLICY\n\n## For the human\n")
        os.utime(dec, (F.epoch(ASKED),) * 2)
    else:
        dec.unlink()
        if state == "undated-pr":
            shared.update(escalated_at=None, pr=7)
    action = "F escalate" if state == "no-hash" else "Restore"
    F.load(JOB)
    if state == "codex":
        result = F.codex_choice(JOB, SID, lambda form: pytest.fail("missing question"))
        assert result["status"] == "rejected" and action in result["message"]
    else:
        assert call(F.dispatch, ["ask-marker", JOB, "--question"]) != 0
        assert action in capsys.readouterr().err
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 0" in text and action in text
    assert store.docs[JOB]["rev"] == 0 and not store.removed


@pytest.mark.parametrize("header", ["ESCALATE", "APPROVE", "ESCALATE\nKIND: DEFECT"],
                         ids=["missing-kind", "wrong-verdict", "wrong-kind"])
def test_missing_pr_header(chat, monkeypatch, capsys, header):
    """Never recommend an escalation that the current PR decision cannot run."""
    shared = chat["store"].docs[JOB]
    shared.update(phase="pr-open", pr=7, kind=None, asked_at=ASKED, escalated_at=None,
                  asked_q=F.chat_qhash("Original question?"), decision={"verdict": "ESCALATE", "kind": "POLICY"})
    path = chat["jobs"] / JOB / "decision.md"
    path.write_text(f"{header}\n\n## For the human\nDifferent question?\n")
    text = digest(chat, monkeypatch, capsys)
    assert "Restore" in text and "F escalate" not in text and "Different question" not in text
    assert "Restore" in answers(capsys)[1]["reply_problem"]
    assert call(F.dispatch, ["ask-marker", JOB, "--question"]) == 1
    assert "Restore" in capsys.readouterr().err
    assert not chat["store"].notes and shared["rev"] == 0


@pytest.mark.parametrize("state", ["held", "held-rewrite", "away-rewrite", "held-away"])
def test_parked_digest(chat, monkeypatch, capsys, state):
    """A held job stays quiet. A stale local copy cannot supply a remote prompt."""
    shared = chat["store"].docs[JOB]
    if state.endswith("-rewrite"):
        shared["asked_q"] = F.chat_qhash("Which checks should run?")
    if state == "held-away":
        shared["home"] = "other-mac"
        (chat["jobs"] / JOB / "decision.md").unlink()
    if state.startswith("held"):
        shared["hold"] = "paused"
    else:
        shared["home"] = "other-mac"
    text = digest(chat, monkeypatch, capsys)
    assert "May CI" not in text and "F escalate" not in text
    if state.startswith("held"):
        assert "WAITING ON HUMAN: 0" in text and "FACTORY PROCESSING: 1" in text
        assert "on hold" in text
    else:
        # An unanswered remote question still counts, just as it does
        # without a local file. Never ask or refresh from this copy.
        assert "WAITING ON HUMAN: 1" in text and "FACTORY PROCESSING" not in text
        assert "check the current question on the home Mac" in text
        assert F.dialog_unavailable(F.load(JOB))
        assert call(F.cmd_escalate, JOB, "POLICY") == 1 and not chat["store"].notes


@pytest.mark.parametrize("state", ["away", "held", "resolving", "missing"])
def test_refresh_location(chat, capsys, state):
    """A local rewrite is no reason to re-escalate work we cannot handle."""
    store = chat["store"]
    shared = store.docs[JOB]
    shared["asked_q"] = F.chat_qhash("Which checks should run?")
    if state == "away":
        shared["home"] = "other-mac"
    elif state == "held":
        shared["hold"] = "paused"
    elif state == "resolving":
        shared["resolve"] = {"escalated_at": ASKED}
    else:
        shared.update(phase="pr-open", kind=None, asked_at=ASKED, escalated_at=None)
        (chat["jobs"] / JOB / "decision.md").write_text("APPROVE\n\n## Why\nDone\n")
    d = F.load(JOB)
    code, result = answers(capsys)
    assert code == 1 and result["reply_problem"] and "F escalate" not in result["reply_problem"]
    assert call(F.post_question, d) == 1
    assert call(F.dispatch, ["ask-marker", JOB, "--question"]) != 0
    problem = F.chat_dialog_problem(ASK_Q["question"], receipt={})
    assert problem and "F escalate" not in problem + capsys.readouterr().err
    assert not store.notes and shared["rev"] == 0
    if state != "missing":
        (chat["jobs"] / JOB / "decision.md").unlink()
        assert call(F.dispatch, ["ask-marker", JOB, "--question"]) != 0
        expected = {"held": "hold", "away": "home Mac", "resolving": "interrupted resolution"}
        assert expected[state] in capsys.readouterr().err


@pytest.mark.parametrize("state", ["earlier", "empty", "tied"])
def test_missing_saved_discovery(chat, monkeypatch, capsys, state):
    """A short read must reach collection once, then wait for the missing proof."""
    rows = submit(chat, monkeypatch, capsys, "linear")
    if state != "empty":
        at = LATER if state == "tied" else "2099-12-04T12:03:00Z"
        rows.append(reply(rows[0], "latest", CORRECTION, at))
        assert answers(capsys)[1]["status"] == "saved"
    saved = F.load(JOB)
    last = rows.pop()
    assert F.has_new_reply(saved, rows, F.time.monotonic() + 1)
    assert answers(capsys)[0] == 1
    paused = F.load(JOB)
    assert paused["answered"]["deferred"] == "missing"
    assert paused["answered"]["sha"] == saved["answered"]["sha"]
    assert not F.has_new_reply(paused, rows, F.time.monotonic() + 1)
    assert call(F.cmd_reopen, JOB, []) == 1
    rows.append(last)
    assert F.has_new_reply(paused, rows, F.time.monotonic() + 1)
    capsys.readouterr()
    assert answers(capsys)[1]["status"] == "saved"
    assert F.load(JOB)["answered"]["sha"] == saved["answered"]["sha"]
    assert call(F.cmd_reopen, JOB, []) == 0


def test_missing_reply_recovery(chat, monkeypatch, capsys):
    """Distinguish a slow read from the recovery path for a confirmed deletion."""
    store = chat["store"]
    rows = store.notes.setdefault("GOO-1", [])
    rows.append(dict(id="flat", body="Owner: " + PRIVATE, user=LINEAR_ME, createdAt=LATER))
    assert answers(capsys)[1]["status"] == "saved"
    rows.clear()
    os.utime(chat["jobs"] / JOB / "decision.md", (F.epoch(LATER) + 10,) * 2)
    assert answers(capsys)[0] == 1
    assert "--defer" not in digest(chat, monkeypatch, capsys)
    job = store.docs[JOB]
    since = job["updated_at"]
    monkeypatch.setattr(F, "now", lambda: since + 3700)
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 0" in text and "deletion" in text and f"F answers {JOB} --defer" in text
    assert job["answered"]["deferred"] == "missing"
    assert call(F.cmd_reopen, JOB, []) == 1
    assert call(F.dispatch, ["answers", JOB, "--defer"]) == 0
    assert call(F.dispatch, ["ask-marker", JOB, "--question"]) == 0
    assert not store.removed


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("scenario", ["saved", "interrupted", "correction", "lost-confirmation"])
def test_delivery(chat, monkeypatch, capsys, request, channel, scenario):
    """Repeat a pass before and after the transition. No second owner action."""
    store = chat["store"]
    rows = submit(chat, monkeypatch, capsys, channel, interrupted=scenario == "interrupted")
    extra_prompts = 0
    if scenario == "interrupted":
        assert "answered" not in store.docs[JOB]
        if channel != "linear":  # Linear only becomes visible after the next remote read.
            assert call(F.cmd_chat_pending) == 0
            extra_prompts += "WAITING ON HUMAN: 1" in digest(chat, monkeypatch, capsys)
        assert answers(capsys)[0] == 0
    assert store.docs[JOB]["rev"] == 1
    if scenario == "correction":
        rows.append(reply(rows[0], "correction", CORRECTION, "2099-12-04T12:03:00Z"))
        assert answers(capsys)[0] == 0
        correction = rows.pop()
        for attempt in range(3):
            code, result = answers(capsys)
            assert code == 1 and result.get("deferred") and not result["file"]
            assert call(F.cmd_reopen, JOB, []) == 1
            extra_prompts += "WAITING ON HUMAN: 1" in digest(chat, monkeypatch, capsys)
            assert store.docs[JOB]["rev"] == 3  # one save, one correction, one pause
        rows.append(correction)
        assert answers(capsys)[1]["answers"][-1]["body"] == CORRECTION
    assert call(F.cmd_chat_pending) == 1
    capsys.readouterr()
    rev = store.docs[JOB]["rev"]
    for _ in range(2):
        assert answers(capsys)[1]["status"] == "saved"
        text = digest(chat, monkeypatch, capsys)
        extra_prompts += "WAITING ON HUMAN: 1" in text
    assert F.ESCALATED_LABEL in store.tags["GOO-1"]
    with monkeypatch.context() as m:
        def uncertain(*args, **kwargs):
            post(*args, **kwargs)
            raise F.StoreError("confirmation response lost")
        if scenario == "lost-confirmation":
            post = store.post_comment
            m.setattr(store, "post_comment", uncertain)
        assert call(F.cmd_reopen, JOB, []) == (4 if scenario == "lost-confirmation" else 0)
    if scenario == "lost-confirmation":
        pending = digest(chat, monkeypatch, capsys)
        assert "--cleanup" in pending and "WAITING ON HUMAN: 0" in pending
    for _ in range(2):
        assert call(F.dispatch, ["answers", JOB, "--cleanup"]) == 0
    doc = store.docs[JOB]
    extra_writes = doc["rev"] - rev - 1
    public = [r for r in rows if r.get("body", "").startswith("Factory resumed")]
    request.node.user_properties.extend([
        ("extra_prompts", extra_prompts), ("extra_writes", extra_writes), ("confirmations", len(public)),
    ])
    assert doc["phase"] == "spec" and len(doc["reopens"]) == 1
    assert store.tags["GOO-1"] == ["Feature"] and len(store.removed) == 1
    assert len(public) == 1 and public[0]["parentId"] == rows[0]["id"]
    assert PRIVATE not in json.dumps(public) and CORRECTION not in json.dumps(public)
    assert "FACTORY PROCESSING" not in digest(chat, monkeypatch, capsys)
    assert extra_writes == extra_prompts == 0
    assert "FACTORY PROCESSING: 1" in text


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("scenario", ["cancel", "defer", "defer-after-missing", "stale", "sensitive"])
def test_must_wait(chat, monkeypatch, capsys, channel, scenario):
    rows = submit(chat, monkeypatch, capsys, channel, cancel=scenario == "cancel")
    doc = chat["store"].docs[JOB]
    if scenario == "defer-after-missing":
        with monkeypatch.context() as m:
            m.setattr(F, "chat_rows", lambda d: {})
            m.setattr(F, "answer_comments", lambda d: rows[:1])
            assert answers(capsys)[0] == 1
            assert F.load(JOB)["answered"]["deferred"] == "missing"
            assert call(F.cmd_defer_answer, JOB) == 0
            capsys.readouterr()
            # Another partial read must preserve the intentional deferral
            # and tell the next worker why a new dialog is inappropriate.
            rev = F.load(JOB)["rev"]
            code, result = answers(capsys)
            assert code == 1 and "new decision" in result.get("deferred", "")
            assert F.load(JOB)["rev"] == rev
        saved = F.load(JOB)["answered"]
        assert saved["deferred"] is True and "missing_dialog" not in saved
        assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
        assert call(F.cmd_chat_pending) == 1
        capsys.readouterr()
        assert not answers(capsys)[1]["file"]
    elif scenario == "defer":
        assert call(F.cmd_defer_answer, JOB) == 0
    elif scenario == "stale":
        doc["round"] += 1
    elif scenario == "sensitive":
        doc["kind"] = "SENSITIVE"
    else:
        assert "answered" not in doc
    assert "WAITING ON HUMAN: 1" in digest(chat, monkeypatch, capsys)
    assert call(F.cmd_reopen, JOB, []) == 1
    assert chat["store"].docs[JOB]["phase"] == "escalated"
    assert not chat["store"].removed and not any("Factory resumed" in r["body"] for r in rows)
    if scenario == "defer-after-missing":
        rows.append(reply(rows[0], "new", CORRECTION, "2099-12-04T12:03:00Z"))
        capsys.readouterr()
        assert answers(capsys)[1]["status"] == "saved"
        assert call(F.cmd_reopen, JOB, []) == 0


@pytest.mark.parametrize("channel", CHANNELS)
def test_waiter(chat, monkeypatch, capsys, channel):
    submit(chat, monkeypatch, capsys, channel)
    make_job(chat["jobs"], "dependent", linear="GOO-2", phase="blocked",
             waits_on=[{"job": JOB, "kind": "migration"}])
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON JOB: 1" in text and "answer GOO-1's question" not in text
    assert "WAITING ON HUMAN: 0" in text and "FACTORY PROCESSING: 1" in text


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_receipt_returns(chat, monkeypatch, capsys, channel):
    """After a temporarily missing local record becomes readable, retry without a fresh answer."""
    submit(chat, monkeypatch, capsys, channel)
    with monkeypatch.context() as m:
        m.setattr(F, "chat_rows", lambda d: {})
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, []) == 1
        assert call(F.cmd_chat_pending) == 1
    capsys.readouterr()
    assert call(F.cmd_chat_pending) == 0
    assert json.loads(capsys.readouterr().out)["pending"][0]["id"] == JOB
    assert answers(capsys)[1]["status"] == "saved"
    assert call(F.cmd_chat_pending) == 1
    assert call(F.cmd_reopen, JOB, []) == 0


@pytest.mark.parametrize("channel", CHANNELS)
def test_tied_correction(chat, monkeypatch, capsys, channel):
    """A partial read of equal-time answers cannot silently drop either decision."""
    rows = submit(chat, monkeypatch, capsys, channel)
    at = F.load(JOB)["answered"]["at"]
    rows.append(reply(rows[0], "correction", CORRECTION, at))
    assert len(answers(capsys)[1]["answers"]) == 2
    missing = rows.pop()
    assert answers(capsys)[0] == 1
    assert call(F.cmd_reopen, JOB, []) == 1
    assert call(F.cmd_chat_pending) == 1
    capsys.readouterr()
    assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    rows.append(missing)
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    assert len(answers(capsys)[1]["answers"]) == 2


def test_edited_reply(chat, monkeypatch, capsys):
    rows = submit(chat, monkeypatch, capsys, "linear")
    rows[-1]["editedAt"] = "2026-11-24T11:02:00Z"
    assert answers(capsys)[1]["reply_problem"] == F.EDIT_NOTICE
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 1" in text and "new decision" in text
    assert call(F.cmd_reopen, JOB, []) == 1
    rows.append(reply(rows[0], "fresh", CORRECTION, "2026-11-24T11:03:00Z"))
    assert answers(capsys)[1]["status"] == "saved"


def test_stalled_delivery(chat, monkeypatch, capsys):
    submit(chat, monkeypatch, capsys, "claude")
    job = chat["store"].docs[JOB]
    monkeypatch.setattr(F, "now", lambda: job["updated_at"] + 3700)
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 0" in text and "F answers " + JOB in text and "61 min" in text
    job.update(resolve={"escalated_at": job["escalated_at"]})
    assert "finish F resolve" in digest(chat, monkeypatch, capsys)


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_tied_receipt_returns(chat, monkeypatch, capsys, channel):
    """A visible Linear reply at the same time cannot recover a *local* receipt."""
    rows = submit(chat, monkeypatch, capsys, channel)
    at = F.load(JOB)["answered"]["at"]
    rows.append(reply(rows[0], "also", CORRECTION, at))
    assert len(answers(capsys)[1]["answers"]) == 2
    with monkeypatch.context() as m:
        m.setattr(F, "chat_rows", lambda d: {})
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, []) == 1
        assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    assert call(F.cmd_chat_pending) == 0
    capsys.readouterr()
    assert len(answers(capsys)[1]["answers"]) == 2
    assert call(F.cmd_chat_pending) == 1


def test_reordered_replies(chat, monkeypatch, capsys):
    rows = submit(chat, monkeypatch, capsys, "linear")
    rows.append(reply(rows[0], "also", CORRECTION, LATER))
    assert len(answers(capsys)[1]["answers"]) == 2
    doc = F.load(JOB)
    assert "latest_reply_id" not in doc["answered"]
    rows[1:] = reversed(rows[1:])
    assert answers(capsys)[1]["status"] == "saved"
    assert F.load(JOB)["rev"] == doc["rev"]


def test_followup_captured(chat, monkeypatch, capsys):
    """After a deliberate deferral, only a completed *new* choice ends the reminder."""
    with monkeypatch.context() as m:
        first = prepare_choice(chat, m, capsys)
        rows = chat["store"].notes["GOO-1"]
        root, = rows
        root["createdAt"] = ASKED
        rows.append(reply(root, "first", PRIVATE, LATER))
        assert answers(capsys)[0] == 0
        assert call(F.cmd_defer_answer, JOB) == 0
        capsys.readouterr()
        chat["clock"]["ts"] = "2026-11-24T11:03:00Z"
        assert hook(m, capsys, dict(first, tool_use_id="fresh")) == ""
        assert "WAITING ON HUMAN: 1" in digest(chat, m, capsys)
        fresh = ask_entries(ASK_Q, {"questions": [ASK_Q], "answers": {Q1: CORRECTION}}, tid="fresh")
        fresh[-1]["timestamp"] = "2026-11-24T11:04:00Z"
        write_transcript(chat["tp"], fresh)
    assert call(F.cmd_chat_pending) == 0
    assert "WAITING ON HUMAN: 0" in digest(chat, monkeypatch, capsys)
    assert answers(capsys)[1]["answers"][-1]["body"] == CORRECTION


def test_correction_after_older_edit(chat, monkeypatch, capsys):
    """An earlier edit cannot turn a delayed read of a fresh correction into a reminder."""
    rows = submit(chat, monkeypatch, capsys, "linear")
    rows[-1]["editedAt"] = "2026-11-24T11:02:00Z"
    assert answers(capsys)[1]["reply_problem"] == F.EDIT_NOTICE
    rows.append(reply(rows[0], "fresh", CORRECTION, "2026-11-24T11:03:00Z"))
    assert answers(capsys)[1]["status"] == "saved"
    missing = rows.pop()
    for _ in range(2):
        code, result = answers(capsys)
        assert code == 1 and result.get("deferred") and result.get("reply_problem") != F.EDIT_NOTICE
        assert call(F.cmd_claimable, ["GOO-1"]) == 0
        info = json.loads(capsys.readouterr().out)
        assert not info["resume"] and not info.get("reply_problem")
        assert "waits on the owner" not in info["taken"]["GOO-1"]
        assert "WAITING ON HUMAN: 0" in digest(chat, monkeypatch, capsys)
    rows.append(missing)
    assert answers(capsys)[1]["status"] == "saved"


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_late_tie(chat, monkeypatch, capsys, channel):
    rows = submit(chat, monkeypatch, capsys, channel)
    at = F.load(JOB)["answered"]["at"]
    rows.append(reply(rows[0], "also", CORRECTION, at))
    with monkeypatch.context() as m:
        m.setattr(F, "chat_rows", lambda d: {})
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, []) == 1
    assert call(F.cmd_chat_pending) == 0
    capsys.readouterr()
    assert len(answers(capsys)[1]["answers"]) == 2
    assert "latest_reply_id" not in F.load(JOB)["answered"]


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_capture_blocks_second_prompt(chat, monkeypatch, capsys, channel):
    """Another attended session can have an old marker when the shared save fails."""
    submit(chat, monkeypatch, capsys, channel, interrupted=True)
    assert "answered" not in chat["store"].docs[JOB]
    question = F.chat_question(F.load(JOB))
    marked = f"{question} [owner-answer {JOB} q={F.chat_qhash(question)}]"
    assert "F answers " + JOB in F.chat_dialog_problem(marked, receipt={})
    assert call(F.dispatch, ["ask-marker", JOB, "--question"]) != 0
    assert not capsys.readouterr().out
    assert answers(capsys)[1]["status"] == "saved"


@pytest.mark.parametrize("absent", ["linear", "github", "legacy"])
def test_mixed_reply_tie(chat, monkeypatch, capsys, absent):
    """A partial read of a PR and a Linear reply tied for newest cannot pick a winner."""
    store = chat["store"]
    store.docs[JOB].update(pr=7, round=0, escalated_stage="spec")
    F.post_question(F.load(JOB))
    rows = store.notes["GOO-1"]
    root, = rows
    root["createdAt"] = ASKED
    rows.append(reply(root, "first", PRIVATE, LATER))
    pr = [gh_comment("Owner: " + CORRECTION, LATER)]
    if absent == "legacy":
        # Without a comment ID the text can be identical to an earlier
        # reply. That earlier occurrence cannot prove the latest is visible.
        pr.insert(0, dict(pr[0], createdAt="2026-11-24T10:30:00Z"))
    else:
        pr[0]["id"] = "IC_2"
    expected = len(pr) + 1
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": pr})
    capsys.readouterr()
    assert len(answers(capsys)[1]["answers"]) == expected
    assert "latest_reply_id" not in F.load(JOB)["answered"]
    part = rows if absent == "linear" else pr
    missing = part.pop()
    for _ in range(2):
        assert answers(capsys)[0] == 1
        assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    part.append(missing)
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    assert len(answers(capsys)[1]["answers"]) == expected
    assert "latest_reply_id" not in F.load(JOB)["answered"]
    assert call(F.cmd_defer_answer, JOB) == 0
    assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    rows.append(reply(root, "newer", PRIVATE, "2026-11-24T11:05:00Z"))
    monkeypatch.setattr(F, "answer_pr", lambda *a: pytest.fail("unnecessary GitHub read"))
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
