"""Picker stress tests using the bundled fake Linear store and bounded GitHub replies."""

import json
import subprocess
import time

import pytest
import test_factory

F, jobs = test_factory.F, test_factory.jobs

ISSUE = "GOO-1087"


def trace(**data):
    print("AUDIT", json.dumps(data, sort_keys=True), flush=True)


def row(i, claimed=False):
    return {
        "number": i,
        "body": ("Fixes " if claimed else "See follow-up ") + ISSUE,
        "title": "Update the docs",
        "headRefName": f"work/{i}",
    }


def pick(monkeypatch, capsys, gh, ids=(ISSUE,)):
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    monkeypatch.setattr(F, "gh", gh)
    capsys.readouterr()
    F.cmd_claimable(list(ids))
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("position", [1, 49, 50, 51, 75])
def test_pr_search_boundary(jobs, monkeypatch, capsys, position):
    data = [row(i, claimed=(i == position)) for i in range(1, 76)]
    limits = []

    def search(*args, **kw):
        limit = int(args[args.index("--limit") + 1])
        limits.append(limit)
        return subprocess.CompletedProcess(args, 0, json.dumps(data[:limit]), "")

    got = pick(monkeypatch, capsys, search)
    trace(
        kind="claim-window",
        position=position,
        limits=limits,
        free=got["free"],
        taken=got["taken"],
        next=got["next"],
    )
    assert ISSUE not in got["free"], "A real claiming PR exists after the returned page"


@pytest.mark.parametrize(
    "shape",
    [
        "timeout",
        "bad-json",
        "no-hits",
        "rate-limited",
        "missing",
        "body-only",
        "number-only",
        "wrong-type",
        "null-title",
        "complete",
    ],
)
def test_pr_read_shapes(jobs, monkeypatch, capsys, shape):
    item = row(12)
    if shape == "missing":
        item.pop("headRefName")
    if shape == "number-only":
        item = {"number": 12}
    if shape == "body-only":
        item = {"number": 12, "body": "Just a follow-up"}
    if shape == "wrong-type":
        item["title"] = ["not a string"]
    if shape == "null-title":
        item["title"] = None

    def search(*args, **kw):
        if shape == "timeout":
            raise subprocess.TimeoutExpired(args, 30)
        if shape == "bad-json":
            return subprocess.CompletedProcess(args, 0, "[", "")
        if shape == "rate-limited":
            return subprocess.CompletedProcess(args, 1, "", "rate limit")
        return subprocess.CompletedProcess(args, 0, json.dumps([] if shape == "no-hits" else [item]), "")

    got = pick(monkeypatch, capsys, search)
    trace(kind="claim-shape", shape=shape, free=got["free"], next=got["next"])
    if shape in ("complete", "no-hits"):
        assert got["free"] == [ISSUE]
    else:
        assert ISSUE not in got["free"], "Incomplete search row incorrectly treated as an unclaimed issue"


def test_mixed_15_with_outages(jobs, monkeypatch, capsys):
    ids = [f"GOO-{i}" for i in range(1, 16)]

    def search(*args, **kw):
        if args[:2] == ("api", "graphql"):
            return subprocess.CompletedProcess(args, 1, "", "bulk lookup unavailable")
        iss = args[args.index("--search") + 1].strip('"')
        i = int(iss.split("-")[1])
        if i % 3 == 0:
            raise subprocess.TimeoutExpired(args, 30)
        return subprocess.CompletedProcess(
            args, 0, json.dumps([dict(row(i), title=iss)] if i % 3 == 1 else []), ""
        )

    got = pick(monkeypatch, capsys, search, ids)
    trace(
        kind="mixed-window", free=len(got["free"]), unchecked=len(got.get("unchecked", [])), next=got["next"]
    )
    assert got["free"] == ids[1::3]
    assert set(got["taken"]) == set(ids[::3] + ids[2::3])
    assert got["next"] == "continue"


def test_15_timeouts_cost(jobs, monkeypatch, capsys):
    deadlines = []
    monkeypatch.setattr(F.time, "monotonic", lambda: sum(deadlines))

    def fail(*args, **kw):
        deadlines.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(args, 30)

    got = pick(monkeypatch, capsys, fail, [f"GOO-{i}" for i in range(1, 16)])
    trace(
        kind="timeouts",
        process_count=len(deadlines),
        per_request=deadlines[0],
        modeled_seconds=sum(d or 0 for d in deadlines),
        next=got["next"],
    )
    assert not got["free"] and len(got["unchecked"]) == 15
    assert sum(deadlines) <= 60 and got["next"] == "retry_next_tick"


@pytest.mark.parametrize("size", [100, 1000, 5000])
def test_long_closing_list(jobs, size):
    body = "Fixes " + ", ".join(f"GOO-{10000 + i}" for i in range(size)) + ". See follow-up GOO-1087."
    t = time.monotonic()
    assert not F.body_closes_issue(body, ISSUE)
    assert F.body_closes_issue(body, f"GOO-{9999 + size}")
    trace(kind="closing-list", refs=size, ms_two_lookups=round(1000 * (time.monotonic() - t), 3))


def test_full_page_is_not_proof_of_no_claim(jobs, monkeypatch, capsys):
    def full(*args, **kw):
        limit = int(args[args.index("--limit") + 1])
        return subprocess.CompletedProcess(args, 0, json.dumps([row(i + 1) for i in range(limit)]), "")

    got = pick(monkeypatch, capsys, full)
    assert got["unchecked"] == [ISSUE] and got["next"] == "retry_next_tick"


def test_batch_deadline_preserves_verified_work(jobs, monkeypatch, capsys):
    clock = [0]
    deadlines = []
    monkeypatch.setattr(F.time, "monotonic", lambda: clock[0])

    def slow(*args, timeout, **kw):
        deadlines.append(timeout)
        if len(deadlines) == 1:
            clock[0] += 10
            data = {"p0": page([]), **{f"p{i}": page([row(n) for n in range(1, 11)], more=True)
                                    for i in range(1, 15)}}
            return subprocess.CompletedProcess(args, 0, json.dumps({"data": data}), "")
        clock[0] += timeout
        raise subprocess.TimeoutExpired(args, timeout)

    ids = [f"GOO-{i}" for i in range(1, 16)]
    got = pick(monkeypatch, capsys, slow, ids)
    assert deadlines == [15, 30, 20] and clock[0] == 60
    assert got["free"] == ids[:1] and got["unchecked"] == ids[1:]
    assert got["next"] == "continue"


def test_one_github_read_per_picker_window(jobs, monkeypatch, capsys):
    ids = [f"GOO-{i}" for i in range(1, 16)]
    calls = []

    def search(*args, timeout):
        calls.append(args)
        assert 0 < timeout <= 30
        if args[:2] != ("api", "graphql"):
            return subprocess.CompletedProcess(args, 0, "[]", "")
        assert F.ro_gh_problem(list(args)) is None
        assert list(args[5::2]) == [f'q{i}=( "{key}" ) repo:{F.GH_REPO} type:pr'
                                    for i, key in enumerate(ids)]
        pages = {f"p{i}": page([]) for i in range(15)}
        pages["p0"] = page([dict(row(4), title="Fix GOO-1")])
        pages["p1"] = page([dict(row(5), body="See GOO-2")])
        pages["p2"] = page([dict(row(6), body="Closes GOO-3")])
        return subprocess.CompletedProcess(args, 0, json.dumps({"data": pages}), "")

    got = pick(monkeypatch, capsys, search, ids)
    assert len(calls) == 1
    assert got["taken"] == {"GOO-1": "PR #4 exists", "GOO-3": "PR #6 exists"}
    assert got["free"] == [ids[1], *ids[3:]]


def page(nodes, more=False):
    return {"nodes": nodes, "issueCount": len(nodes) + int(more), "pageInfo": {"hasNextPage": more}}


def test_watchdog_skips_only_confirmed_open_prs(jobs, monkeypatch, capsys):
    for n in range(1, 16):
        test_factory.make_job(jobs, f"j{n:02}", phase="pr-open", pr=n)
    calls = []

    def read(*args, timeout):
        calls.append(args)
        if args[:2] == ("api", "graphql"):
            assert F.ro_gh_problem(list(args)) is None
            repo = {f"p{i}": {"number": i + 1, "state": "OPEN"} for i in range(15)}
            repo.update(nameWithOwner=F.GH_REPO, p0={"number": 1, "state": "MERGED"},
                        p1=None, p2={"number": 1, "state": "OPEN"})
            return subprocess.CompletedProcess(args, 0, json.dumps({"data": {"repository": repo}}), "")
        assert args[:2] == ("pr", "view")
        return subprocess.CompletedProcess(args, 0, '{"state":"OPEN"}', "")

    monkeypatch.setattr(F, "gh", read)
    monkeypatch.setattr(F, "gc_worktrees", lambda *a: None)
    F.cmd_gc(True)
    assert len(calls) == 4
    assert [a[2] for a in calls[1:]] == ["1", "2", "3"]
    assert all(d["phase"] == "pr-open" for d in F.STORE.docs.values())


def test_partial_pr_pages_never_free_an_issue(jobs, monkeypatch, capsys):
    ids = [f"GOO-{i}" for i in range(1, 14)]
    calls = []

    def search(*args, timeout):
        calls.append(args)
        if args[:2] == ("pr", "list"):
            return subprocess.CompletedProcess(args, 0, json.dumps([dict(row(35), title="GOO-4")]), "")
        pages = {"p0": page([]), "p1": None, "p2": dict(page([]), issueCount=1),
                 "p3": page([row(i) for i in range(1, 11)], more=True),
                 "p4": page([None]), "p5": dict(page([]), issueCount=False),
                 "p6": dict(page([]), pageInfo={}), "p7": dict(page([]), pageInfo={"hasNextPage": 0}),
                 "p8": page([dict(row(9), body=None)]), "p9": dict(page([], more=True), issueCount=200),
                 "p10": page([row(3)] * 11), "p11": page([row(3), row(3)])}
        return subprocess.CompletedProcess(args, 0, json.dumps({"data": pages}), "")

    got = pick(monkeypatch, capsys, search, ids)
    assert len(calls) == 2 and '"GOO-4"' in calls[1]
    assert got["free"] == ["GOO-1"]
    assert got["taken"]["GOO-4"] == "PR #35 exists"
    assert got["unchecked"] == ids[1:3] + ids[4:]


@pytest.mark.parametrize("search", [True, False])
def test_read_only_allows_only_exact_batch_commands(jobs, search):
    keys = ["GOO-1", "GOO-2"] if search else ["1", "2"]
    args = F.pr_window_args(search, keys)
    assert not F.ro_gh_problem(args)
    for bad in (args + ["--input", "-"], args[:3] + ["query=mutation{bad}"] + args[4:],
                args[:-1] + ["n1=@file"], args[:-1] + ["query=mutation{bad}"],
                args[:-2] + ["--input", "-"], F.pr_window_args(search, keys * 8)):
        assert F.ro_gh_problem(bad)


def test_incomplete_watchdog_response_saves_no_reads(jobs, monkeypatch):
    docs = [dict(pr=n, phase="blocked") for n in (41, 42)]
    for name, errors in [("elsewhere/repo", []), (F.GH_REPO, [{"message": "incomplete"}])]:
        data = {"repository": {"nameWithOwner": name, "p0": {"number": 41, "state": "OPEN"}}}
        monkeypatch.setattr(F, "gh", lambda *a, **kw: subprocess.CompletedProcess(
            a, 0, json.dumps({"data": data, "errors": errors}), ""))
        assert not F.gc_open_prs(docs)


def backlog_item(n, **values):
    return dict({"identifier": f"GOO-{n}", "title": "Private text", "priority": 3,
                 "createdAt": "2026-12-01T00:00:00Z", "state": {"name": "Todo"},
                 "team": {"key": "GOO"}, "project": None, "children": {"nodes": []},
                 "labels": {"nodes": [], "pageInfo": {"hasNextPage": False}}}, **values)


def shortlist(monkeypatch, capsys, pages, cycle=False):
    store = F.LinearStore()
    calls = []

    def read(query, args):
        assert query.startswith("query(") and "description" not in query and args["team"] == "GOO"
        assert len(calls) < len(pages)
        n = len(calls)
        calls.append(args["after"])
        return {"issues": {"nodes": pages[n], "pageInfo": {"hasNextPage": cycle or n + 1 < len(pages),
                                                         "endCursor": "same" if cycle else str(n)}}}

    monkeypatch.setattr(store, "gql", read)
    monkeypatch.setattr(F, "STORE", F.ReadOnlyStore(store))
    F.cmd_shortlist()
    output = capsys.readouterr().out
    assert "Private text" not in output
    return json.loads(output), calls


def test_claude_shortlist_exclusions_and_routing(jobs, monkeypatch, capsys):
    manual = F.read_profile("swe-factory")["linear"]
    extra = dict(F.read_profile("nous"), name="docs", linear={"team": "GOO", "project": "Docs"})
    orig = F.read_profile
    monkeypatch.setattr(F, "profile_names", lambda: ["nous", "docs", "swe-factory"])
    monkeypatch.setattr(F, "read_profile", lambda k: extra if k == "docs" else orig(k))
    def labelled(name):
        return {"nodes": [{"name": name}], "pageInfo": {"hasNextPage": False}}

    first = [backlog_item(1, project={"id": manual["project_id"], "name": "Renamed"}),
             backlog_item(2, project={"name": manual["project"]}),
             backlog_item(3, labels=labelled("Security")), backlog_item(4, labels=labelled("factory-skip")),
             backlog_item(5, children={"nodes": [{"id": "child"}]}), backlog_item(6, title="[Owner] sign"),
             backlog_item(7, priority=0), backlog_item(8, labels=labelled("factory-escalated"))]
    second = [backlog_item(9, priority=1, project={"name": "Docs"}),
              backlog_item(10, createdAt="2026-11-01T01:00:00+01:00"),
              backlog_item(11, project={"id": "different-id", "name": manual["project"]})]
    out, calls = shortlist(monkeypatch, capsys, [first, second])
    assert calls == [None, "0"]
    assert out["windows"] == [["GOO-9", "GOO-10", "GOO-8", "GOO-7"]]
    assert out["repos"] == {"GOO-9": "docs"} and out["resume_only"] == ["GOO-8"]


def test_claude_shortlist_rotates_after_cursor_without_writes(jobs, monkeypatch, capsys):
    cursor = F.FACTORY / "scan-cursor.txt"
    cursor.write_text("GOO-170\n")
    rows = [backlog_item(n) for n in range(100, 180)]
    out, _ = shortlist(monkeypatch, capsys, [rows[:40], rows[40:]])
    keys = [r["identifier"] for r in rows]
    assert [len(w) for w in out["windows"]] == [15] * 4
    assert sum(out["windows"], []) == keys[:15] + keys[71:] + keys[15:51]
    assert cursor.read_text() == "GOO-170\n"


def test_combined_shortlist_reads_one_inventory_for_three_windows(jobs, monkeypatch, capsys):
    rows = [backlog_item(n) for n in range(100, 139)]
    rows[0]["labels"]["nodes"].append({"name": "factory-escalated"})
    keys = [r["identifier"] for r in rows]
    reads = []
    monkeypatch.setattr(F.STORE, "backlog", lambda team: rows)
    monkeypatch.setattr(F, "READ_ONLY", True)
    monkeypatch.setattr(F, "all_jobs", lambda: reads.append("inventory") or [])
    monkeypatch.setattr(F, "git", lambda *a, **kw: reads.append(a[0]) or "")
    monkeypatch.setattr(F, "pr_claims", lambda group, deadline: {key: [] for key in group[:-1]})
    F.dispatch(["shortlist", "--with-claims"])
    output = capsys.readouterr().out
    assert "Private text" not in output
    result = json.loads(output)
    assert [len(w) for w in result["windows"]] == [15, 15, 9]
    assert reads == ["inventory", "ls-remote", "branch", "worktree"]
    assert result["checks"]["nous"]["unchecked"] == keys[-1:]
    assert result["checks"]["nous"]["next"] == "continue"
    assert result["review"] == keys[1:-1]
    assert not (F.FACTORY / "scan-cursor.txt").exists()


def test_combined_shortlist_never_fetches_outside_read_only(jobs, capsys):
    with pytest.raises(SystemExit) as exc:
        F.dispatch(["shortlist", "--with-claims"])
    assert exc.value.code == 2


@pytest.mark.parametrize("case", ["empty", "cycle", "duplicate", "labels", "id", "priority", "project"])
def test_claude_shortlist_partial_reads_stop_the_pass(jobs, monkeypatch, capsys, case):
    item = backlog_item(2)
    if case == "labels":
        item["labels"]["pageInfo"]["hasNextPage"] = True
    elif case == "id":
        item["identifier"] = "GOO-2 --repo foo"
    elif case == "priority":
        item["priority"] = True
    elif case == "project":
        del item["project"]
    elif case == "duplicate":
        item["identifier"] = "GOO-1"
    pages = [[backlog_item(1)], [item] if case != "empty" else None]
    assert test_factory.call(shortlist, monkeypatch, capsys, pages, case == "cycle") == 4
    assert not capsys.readouterr().out


def test_combined_shortlist_keeps_rank_across_repositories(jobs, monkeypatch, capsys):
    rows = [backlog_item(1), backlog_item(2, project={"name": "Docs"}), backlog_item(3),
            backlog_item(4, project={"name": "SWE Factory"})]
    rows[0]["labels"]["nodes"].append({"name": "factory-escalated"})
    docs = dict(F.read_profile("nous"), name="docs", linear={"team": "GOO", "project": "Docs"})
    original = F.read_profile
    monkeypatch.setattr(F, "profile_names", lambda: ["nous", "docs", "swe-factory"])
    monkeypatch.setattr(F, "read_profile", lambda k: docs if k == "docs" else original(k))
    monkeypatch.setattr(F.STORE, "backlog", lambda team: rows)
    monkeypatch.setattr(F, "READ_ONLY", True)
    calls = {}

    def check(keys):
        calls[F.CTX.REPO_NAME] = keys
        if F.CTX.REPO_NAME == "docs":
            return {"free": keys, "resume": {}}
        return {"free": keys[1:], "resume": {keys[0]: "example"}}

    monkeypatch.setattr(F, "claimable_result", check)
    F.dispatch(["shortlist", "--with-claims"])
    result = json.loads(capsys.readouterr().out)
    assert result["review"] == ["GOO-1", "GOO-2", "GOO-3"]
    assert calls == {"nous": ["GOO-1", "GOO-3"], "docs": ["GOO-2"]}
    assert F.CTX.REPO_NAME == "nous"


def current_item(n, **changes):
    row = backlog_item(n, description="Wait for #42.\nSee also #43.", assignee=None,
                       inverseRelations={"nodes": [], "pageInfo": {"hasNextPage": False}})
    row["children"]["pageInfo"] = {"hasNextPage": False}
    row.update(changes)
    return row


def dependency_pass(monkeypatch, rows, current, *, claims=None):
    calls = []
    store = F.LinearStore()

    def read(query, variables):
        assert query.startswith("query(") and "inverseRelations(" in query and "viewer{id}" in query
        assert len(variables) <= 15
        calls.append(list(variables.values()))
        # The order of JSON keys is not the ranking of the issues.
        data = {alias: current[key] for alias, key in reversed(list(variables.items())) if key in current}
        return {"viewer": {"id": "viewer"}, **data}

    monkeypatch.setattr(store, "gql", read)
    monkeypatch.setattr(store, "backlog", lambda team: rows)
    monkeypatch.setattr(F, "STORE", F.ReadOnlyStore(store))
    monkeypatch.setattr(F, "READ_ONLY", True)
    monkeypatch.setattr(F, "claimable_result", claims or (lambda keys: {"free": keys, "resume": {}}))
    return calls


def test_shortlist_batches_only_review_and_refreshes_blockers(jobs, monkeypatch, capsys):
    rows = [backlog_item(n) for n in range(100, 121)]
    keys = [r["identifier"] for r in rows]
    current = {key: current_item(int(key.split("-")[1])) for key in keys}
    current[keys[0]]["assignee"] = {"id": "viewer"}
    current[keys[1]]["assignee"] = {"id": "other"}
    current[keys[2]]["description"] = None
    nodes = current[keys[0]]["inverseRelations"]["nodes"]
    for kind, state in [("blocks", "In Progress"), ("blocks", "Done"), ("blocks", "Canceled"),
                        ("related", "In Progress")]:
        nodes.append({"type": kind, "issue": {"identifier": f"OTHER-{len(nodes)}", "state": {"name": state}},
                      "relatedIssue": {"identifier": keys[0]}})

    def claims(ids):
        return {"free": ids[1:-2], "resume": {ids[0]: "example"}, "unchecked": ids[-2:]}

    calls = dependency_pass(monkeypatch, rows, current, claims=claims)
    for state in ("In Progress", "Done"):
        nodes[0]["issue"]["state"]["name"] = state
        F.dispatch(["shortlist", "--with-dependencies"])
        result = json.loads(capsys.readouterr().out)
        evidence = result["dependencies"]
        assert list(evidence) == result["review"] == keys[:-2]
        assert evidence[keys[0]]["blockedBy"] == {"OTHER-0": state, "OTHER-1": "Done", "OTHER-2": "Canceled"}
        assert evidence[keys[0]]["assignee"] == "viewer"
        assert evidence[keys[1]]["assignee"] == "other"
        assert result["requests"][keys[2]] == []
        assert result["requests"][keys[3]] == ["Wait for #42.\nSee also #43."]
        assert evidence[keys[3]]["title"] == "Private text"
        assert result["checks"]["nous"]["unchecked"] == keys[-2:]
    assert calls == [keys[:15], keys[15:-2]] * 2


@pytest.mark.parametrize("case", ["absent", "null", "wrong issue", "team", "state", "assignee", "project",
                                  "empty project id", "labels", "children", "inverseRelations", "pageInfo", "relation",
                                  "blocker", "target", "description", "transport", "viewer"])
def test_dependency_shortlist_stops_on_partial_reads(jobs, monkeypatch, capsys, case):
    item = current_item(1)
    current = {"GOO-1": item}
    dependency_pass(monkeypatch, [backlog_item(1)], current)
    if case == "absent":
        current.clear()
    elif case == "null":
        current["GOO-1"] = None
    elif case == "wrong issue":
        item["identifier"] = "GOO-2"
    elif case == "team":
        item["team"]["key"] = "OTHER"
    elif case == "empty project id":
        item["project"] = {"id": "", "name": "SWE Factory"}
    elif case in ("labels", "children", "inverseRelations"):
        item[case]["pageInfo"]["hasNextPage"] = True
    elif case == "pageInfo":
        del item["inverseRelations"]["pageInfo"]
    elif case in ("relation", "blocker", "target"):
        edge = {"type": "blocks", "issue": {"identifier": "GOO-2", "state": {"name": "Todo"}},
                "relatedIssue": {"identifier": "GOO-1"}}
        if case == "relation":
            del edge["type"]
        elif case == "blocker":
            del edge["issue"]["state"]
        else:
            edge["relatedIssue"]["identifier"] = "GOO-3"
        item["inverseRelations"]["nodes"].append(edge)
    elif case in ("transport", "viewer"):
        def bad(*a):
            if case == "transport":
                raise F.StoreError("network error")
            return {"i0": item}
        monkeypatch.setattr(F.STORE._inner, "gql", bad)
    else:
        del item[case]
    assert test_factory.call(F.dispatch, ["shortlist", "--with-dependencies"]) == 4
    out = capsys.readouterr()
    assert not out.out and "dependenc" in out.err.lower()


def test_dependency_shortlist_never_reads_outside_read_only(jobs):
    assert test_factory.call(F.dispatch, ["shortlist", "--with-dependencies"]) == 2
    assert test_factory.call(F.dispatch, ["shortlist", "--with-dependencies", "--compact"]) == 2
    assert test_factory.call(F.dispatch, ["shortlist", "--compact"]) == 2
    assert test_factory.call(F.dispatch, ["shortlist", "--expand", "GOO-1:" + "a" * 64]) == 2


def test_compact_shortlist_preserves_checks_order_and_full_resume(jobs, monkeypatch, capsys):
    headings = ["## Top fixes", "### 1. Fix the cache expiry", "### 2. Update the test runner"]
    report = "\n".join(headings + ["Run index\n" * 2000])
    rows = [backlog_item(n) for n in range(100, 105)]
    keys = [row["identifier"] for row in rows]
    current = {key: current_item(n, title="[CI] Nightly 2026-01-01: two failures", description=report)
               for n, key in enumerate(keys, 100)}
    current[keys[0]]["inverseRelations"]["nodes"].append(
        {"type": "blocks", "issue": {"identifier": "OTHER-1", "state": {"name": "Todo"}},
         "relatedIssue": {"identifier": keys[0]}})
    current[keys[1]].update(title="[Area] Medium and low findings: stale flags and missing checks",
                            description="Two independent findings.\n\n* Flags\n* Checks\n" + "context " * 120)
    current[keys[2]]["title"] = "Re-measure the build time"
    current[keys[3]]["labels"]["nodes"] = [{"name": "Security"}]
    calls = dependency_pass(monkeypatch, rows, current,
                            claims=lambda ids: {"free": ids[:-1], "resume": {ids[-1]: "job"}})
    args = ["shortlist", "--with-dependencies"]
    F.dispatch(args)
    full = json.loads(capsys.readouterr().out)
    F.dispatch(args + ["--compact"])
    raw = capsys.readouterr().out
    compact = json.loads(raw)
    assert calls == [keys, keys]
    assert compact["review"] == keys and compact["complete"] == len(keys)
    assert "Run index" in raw and len(raw) < len(json.dumps(full)) * 0.75
    evidence = compact["dependencies"]
    assert evidence[keys[0]]["blockedBy"] == {"OTHER-1": "Todo"}
    assert evidence[keys[3]] == {"excluded": "excluded label"}
    assert evidence[keys[0]].pop("scopePreview") == headings
    assert evidence[keys[1]].pop("scopePreview") == ["Two independent findings.", "* Flags", "* Checks"]
    tokens = [evidence[k].pop("previewKey") for k in keys[:2]]
    F.dispatch(["shortlist", "--expand", *tokens])
    expanded = json.loads(capsys.readouterr().out)
    assert calls == [keys, keys, keys[:2]]
    assert expanded["complete"] == 2
    for field in ("dependencies", "requests"):
        assert expanded[field] == {k: full[field][k] for k in keys[:2]}
    assert set(compact["requests"]) == {keys[2], keys[4]}
    assert all("".join(parts) == report for parts in compact["requests"].values())
    for key in keys[:2]:
        assert "".join(full["requests"].pop(key)) == current[key]["description"]
    assert compact == full


@pytest.mark.parametrize("change", ["state", "text", "private", "blocker", "missing", "repo"])
def test_expand_previews_stops_before_printing_on_any_change(jobs, monkeypatch, capsys, change):
    body = "## Priority\n1. Repair A\n2. Update B\n" + "logs\n" * 110
    rows = [backlog_item(1), backlog_item(2)]
    current = {f"GOO-{n}": current_item(n, title="[CI] Daily failures", description=body) for n in (1, 2)}
    calls = dependency_pass(monkeypatch, rows, current)
    F.dispatch(["shortlist", "--with-dependencies", "--compact"])
    tokens = [item["previewKey"] for item in json.loads(capsys.readouterr().out)["dependencies"].values()]
    for invalid in ([], ["GOO-2"], ["bad:" + "0" * 64], [tokens[0]] * 2, tokens * 8):
        assert test_factory.call(F.dispatch, ["shortlist", "--expand", *invalid]) == 2
    assert calls == [["GOO-1", "GOO-2"]]
    capsys.readouterr()
    row = current["GOO-2"]
    if change == "state":
        row["state"]["name"] = "In Progress"
    elif change == "text":
        row["description"] = body.replace("Update B", "Update C")
    elif change == "private":
        row["labels"]["nodes"] = [{"name": "factory-skip"}]
    elif change == "blocker":
        row["inverseRelations"]["nodes"].append(
            {"type": "blocks", "issue": {"identifier": "OTHER-1", "state": {"name": "Todo"}},
             "relatedIssue": {"identifier": "GOO-2"}})
    elif change == "missing":
        del current["GOO-2"]
    else:
        tokens[1] = F.preview_key("docs", dict(row, blockedBy={}))
    assert test_factory.call(F.dispatch, ["shortlist", "--expand", *tokens]) == 4
    out = capsys.readouterr()
    assert not out.out and "changed or incomplete preview" in out.err


@pytest.mark.parametrize("body", [
    "## 1. First\n## 2. Second",
    "## Priority\n1. Only one finding\n## Results\n2. Another observation",
    "## Priority\n1. First\n\n```md\n2. Example\n```",
    "## Priority\n1. First\n2. Second\nScope: only re-measure the first run.",
    "## Priority\n1. First\n2. Second\nPlease fix only the first issue.",
    "## Priority\n1. First\n2. " + "x" * 2000,
])
def test_compact_shortlist_keeps_unclear_reports(body):
    assert not F.scope_preview("[CI] Nightly 2026-01-01", body + "\n" + "details\n" * 1000)


def test_compact_shortlist_keeps_single_measurements_and_requires_explicit_findings():
    tasks = ["## Priority", "1. Retire the old parser", "2. Fix cleanup"]
    body = "\n".join(tasks + ["context\n" * 90])
    assert F.scope_preview("[CI] Nightly failures", body) == tasks
    assert not F.scope_preview("[CI] Nightly: re-measure CI latency", body)
    assert not F.scope_preview("[Data] Low findings", body)
    assert not F.scope_preview("[Data] Low findings", "Two findings.\n* One task.\n" + body)


def test_compact_shortlist_excludes_manual_name_even_with_different_id(jobs, monkeypatch, capsys):
    rows = [backlog_item(1), backlog_item(2)]
    current = {
        "GOO-1": current_item(1, project={"id": "different-id", "name": "SWE Factory"}),
        "GOO-2": current_item(2, project={"id": "p-nous", "name": "NOUS"}),
    }
    dependency_pass(monkeypatch, rows, current)
    F.dispatch(["shortlist", "--with-dependencies", "--compact"])
    result = json.loads(capsys.readouterr().out)
    assert result["review"] == ["GOO-1", "GOO-2"] and result["complete"] == 2
    assert result["dependencies"]["GOO-1"] == {"excluded": "manual or unavailable project"}
    assert result["requests"] == {"GOO-2": [current["GOO-2"]["description"]]}


def test_dependency_shortlist_rechecks_scope_before_printing(jobs, monkeypatch, capsys):
    manual = F.read_profile("swe-factory")["linear"]
    docs = dict(F.read_profile("nous"), name="docs", linear={"team": "GOO", "project": "Docs"})
    original = F.read_profile
    monkeypatch.setattr(F, "profile_names", lambda: ["nous", "docs", "swe-factory"])
    monkeypatch.setattr(F, "read_profile", lambda k: docs if k == "docs" else original(k))
    project = {"id": "docs-project", "name": "Docs"}
    rows = [backlog_item(n) for n in range(1, 10)]
    rows[1]["project"] = project
    current = {r["identifier"]: current_item(n) for n, r in enumerate(rows, 1)}
    current["GOO-1"]["project"] = {"id": manual["project_id"], "name": "Renamed"}
    current["GOO-2"]["project"] = project
    current["GOO-3"]["project"] = project
    current["GOO-4"]["state"]["name"] = "In Progress"
    current["GOO-5"]["title"] = "[Owner] provision"
    current["GOO-6"]["children"] = {"nodes": [{"id": "child"}], "pageInfo": {"hasNextPage": True}}
    for n, label in enumerate(("security", "factory-skip", "factory-escalated"), 7):
        current[f"GOO-{n}"]["labels"]["nodes"] = [{"name": label}]
    calls = dependency_pass(monkeypatch, rows, current)
    F.dispatch(["shortlist", "--with-dependencies"])
    result = json.loads(capsys.readouterr().out)
    evidence = result["dependencies"]
    assert list(evidence) == [r["identifier"] for r in rows]
    assert calls == [[k for k in evidence if k != "GOO-2"], ["GOO-2"]]
    assert F.CTX.REPO_NAME == "nous"
    assert evidence["GOO-2"]["project"] == project
    assert list(result["requests"]) == ["GOO-2"]
    assert [v["excluded"] for v in evidence.values() if "excluded" in v] == [
        "manual or unavailable project", "repository changed", "left Backlog or Todo", "owner-only",
        "has sub-issues", "excluded label", "excluded label", "resume only"]
    assert all(set(v) == {"excluded"} for v in evidence.values() if "excluded" in v)
    del current["GOO-2"]  # failure in a different repo after the first batch succeeded
    assert test_factory.call(F.dispatch, ["shortlist", "--with-dependencies"]) == 4
    assert not capsys.readouterr().out and F.CTX.REPO_NAME == "nous"


def test_dependency_shortlist_large_request_pages_without_loss(jobs, monkeypatch, capsys):
    text = "α" * 41000 + '"\\\n' * 1000 + "\x01" * 1000 + "\nWait for #42.\n"
    item = current_item(1, description=text)
    item["labels"]["nodes"].append({"name": "factory-escalated"})
    dependency_pass(monkeypatch, [backlog_item(1)], {"GOO-1": item},
                    claims=lambda ids: {"free": [], "resume": {ids[0]: "example"}})
    F.dispatch(["shortlist", "--with-dependencies"])
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert max(map(len, raw.splitlines())) < 1850
    assert list(result)[-1] == "complete" and result["complete"] == len(result["review"]) == 1
    assert result["dependencies"]["GOO-1"]["descriptionChars"] == len(text)
    assert "".join(result["requests"]["GOO-1"]) == text


def test_dependency_shortlist_no_partial_output_after_later_failure(jobs, monkeypatch, capsys):
    rows = [backlog_item(n) for n in range(100, 116)]
    calls = dependency_pass(monkeypatch, rows, {f"GOO-{n}": current_item(n) for n in range(100, 115)})
    assert test_factory.call(F.dispatch, ["shortlist", "--with-dependencies"]) == 4
    output = capsys.readouterr()
    assert [len(c) for c in calls] == [15, 1]
    assert not output.out and "GOO-115" in output.err and "Private text" not in output.err
