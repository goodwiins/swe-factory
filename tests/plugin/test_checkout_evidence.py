import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / ".circleci" / "checkout-evidence.py"


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=repo, text=True, stderr=subprocess.PIPE,
        ).strip()

    def commit(path):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture\n", encoding="utf-8")
        git("add", path)
        git("commit", "-m", path)
        return git("rev-parse", "HEAD")

    git("init", "-b", "main")
    commit("base")
    return repo, git, commit


def evidence(repo, base, output):
    return subprocess.run([
        sys.executable, "-I", str(CHECK), "--repository", "example/factory",
        "--base", base, "--workflow-id", "fixture-workflow", "--output", str(output),
    ], cwd=repo, capture_output=True, text=True)


@pytest.mark.parametrize(("path", "macos"), [
    ("README.md", False),
    ("ui/run.sh", True),
    ("payload/factory/bin/factory", True),
    (".circleci/checkout-evidence.py", True),
    (".travis/checkout.sh", True),
    (".travis.yml", True),
])
def test_evidence_identifies_the_tested_tree(checkout, tmp_path, path, macos):
    repo, git, commit = checkout
    base = git("rev-parse", "main")
    git("switch", "-c", "topic")
    head = commit(path)
    output = tmp_path / "evidence.json"

    result = evidence(repo, base, output)

    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text()) == {
        "schema": 1, "repository": "example/factory", "head_sha": head,
        "tree_sha": git("rev-parse", "HEAD^{tree}"), "base_ref": "main",
        "base_sha": base, "workflow_id": "fixture-workflow", "macos_required": macos,
    }


def test_an_advanced_base_requires_a_new_checkout(checkout, tmp_path):
    repo, git, commit = checkout
    git("switch", "-c", "topic")
    commit("topic")
    git("switch", "main")
    base = commit("main-update")
    git("switch", "topic")
    output = tmp_path / "evidence.json"

    stale = evidence(repo, base, output)
    assert stale.returncode == 1
    assert "does not contain main" in stale.stderr
    assert not output.exists()

    git("rebase", "main")
    fresh = evidence(repo, base, output)
    assert fresh.returncode == 0, fresh.stderr
    assert json.loads(output.read_text())["base_sha"] == base


def artifacts(checkout, tmp_path, path="payload/factory/bin/factory"):
    repo, git, commit = checkout
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    commit(path)
    linux = tmp_path / "checkout-evidence.json"
    mac = tmp_path / "macos-result.json"
    run = subprocess.run([
        sys.executable, "-I", str(CHECK), "--repository", "goodwiins/swe-factory",
        "--base", "origin/main", "--workflow-id", "linux-workflow",
        "--branch", "topic", "--job-number", "12", "--output", str(linux),
    ], cwd=repo, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    result = json.loads(linux.read_text())
    del result["branch"], result["job_number"]
    result.update(workflow_id="local", suite="focused", result="passed")
    mac.write_text(json.dumps(result))
    return linux, mac


def verify(repo, *args, checker=CHECK.with_name("check-macos-evidence.py")):
    return subprocess.run([
        sys.executable, "-I", str(checker), *args,
    ], cwd=repo, capture_output=True, text=True)


def test_required_result_and_suite(checkout, tmp_path):
    repo, git, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    assert verify(repo, linux).returncode == 1
    assert verify(repo, linux, mac).returncode == 0
    assert verify(repo, linux, mac, "--full").returncode == 1
    mac.write_text(json.dumps(dict(json.loads(mac.read_text()), suite="full")))
    assert verify(repo, linux, mac, "--full").returncode == 0
    # On main itself the producer and runner use the first parent as base.
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert verify(repo, linux, mac).returncode == 0


def test_docs_only_needs_no_result_unless_full_requested(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path, "docs/ci.md")
    mac.unlink()
    assert verify(repo, linux).returncode == 0
    assert verify(repo, linux, "--full").returncode == 1
    assert verify(repo, linux, mac).returncode == 1


@pytest.mark.parametrize(("field", "bad"), [
    ("head_sha", "1" * 40), ("base_sha", "2" * 40), ("tree_sha", "3" * 40),
    ("base_ref", "dev"), ("repository", "another/factory"), ("schema", True),
    ("workflow_id", ""), ("macos_required", 1), ("suite", "smoke"), ("result", "failed"),
])
def test_wrong_macos_result(checkout, tmp_path, field, bad):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    result = json.loads(mac.read_text())
    result[field] = bad
    mac.write_text(json.dumps(result))
    run = verify(repo, linux, mac)
    assert run.returncode == 1 and field in run.stderr


def test_checkout_evidence_must_match_git(checkout, tmp_path):
    repo, _, commit = checkout
    linux, mac = artifacts(checkout, tmp_path)
    record = json.loads(linux.read_text())
    for bad in (False, 0, "true", None):
        linux.write_text(json.dumps(dict(record, macos_required=bad)))
        run = verify(repo, linux)
        assert run.returncode == 1 and "macos_required" in run.stderr
    linux.write_text(json.dumps(record))
    commit("README.md")
    assert verify(repo, linux, mac).returncode == 1


def test_macos_checkout_cannot_replace_circleci_artifact(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    record = json.loads(mac.read_text())
    del record["suite"], record["result"]
    linux.write_text(json.dumps(record))
    assert verify(repo, linux, mac).returncode == 1


def test_base_advanced_after_both_runs(checkout, tmp_path):
    repo, git, commit = checkout
    linux, mac = artifacts(checkout, tmp_path)
    git("switch", "-c", "other", "origin/main")
    git("update-ref", "refs/remotes/origin/main", commit("other-change"))
    git("switch", "main")
    run = verify(repo, linux, mac)
    assert run.returncode == 1 and "does not contain main" in run.stderr


def test_missing_or_invalid_evidence(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    for broken in ("{", "[]", "{}", '{"bad":NaN,' + mac.read_text()[1:],
                   '{"result":"failed",' + mac.read_text()[1:]):
        mac.write_text(broken)
        run = verify(repo, linux, mac)
        assert run.returncode == 1 and "Traceback" not in run.stderr
    linux.unlink()
    assert verify(repo, linux).returncode == 1


def travis_checkout(repo, event, **env):
    (repo / ".circleci").mkdir(exist_ok=True)
    for script in (CHECK, CHECK.with_name("check-release-version.py")):
        shutil.copy(script, repo / ".circleci")
    return subprocess.run(
        ["bash", str(CHECK.parents[1] / ".travis" / "checkout.sh")],
        cwd=repo, capture_output=True, text=True,
        env=dict(os.environ, TRAVIS_BRANCH="main", TRAVIS_EVENT_TYPE=event, TRAVIS_TAG="",
                 TRAVIS_REPO_SLUG="goodwiins/swe-factory", TRAVIS_BUILD_ID="42", TRAVIS_JOB_ID="86", **env),
    )


@pytest.mark.parametrize("stale", [False, True])
def test_travis_checks_source_instead_of_synthetic_merge(checkout, stale):
    repo, git, commit = checkout
    git("switch", "-c", "topic")
    head = commit("docs/ci.md")
    git("switch", "main")
    if stale:
        commit("main-update")
    base = git("rev-parse", "main")
    git("update-ref", "refs/remotes/origin/main", base)
    git("switch", "--detach", base)
    git("merge", "--no-ff", "-m", "GitHub test merge", head)
    bad = travis_checkout(repo, "pull_request", TRAVIS_PULL_REQUEST_SHA=base, TRAVIS_PULL_REQUEST_BRANCH="topic")
    assert bad.returncode != 0 and "PR head" in bad.stderr
    run = travis_checkout(repo, "pull_request", TRAVIS_PULL_REQUEST_SHA=head, TRAVIS_PULL_REQUEST_BRANCH="topic")
    output = repo / "evidence/checkout-evidence.json"
    if stale:
        assert run.returncode != 0 and "does not contain main" in run.stderr
        assert not output.exists()
        return
    assert run.returncode == 0, run.stderr
    record = json.loads(output.read_text())
    assert (record["head_sha"], record["base_sha"], record["tree_sha"]) == (head, base, git("rev-parse", "HEAD^{tree}"))
    assert (record["branch"], record["workflow_id"], record["job_number"]) == ("topic", "travis:42", "86")
    assert verify(repo, output, "--travis-build", "42").returncode == 0
    assert verify(repo, output, "--travis-build", "43").returncode != 0
    assert verify(repo, output).returncode != 0


def test_travis_main_checks_version_and_first_parent(checkout):
    repo, git, commit = checkout
    base = git("rev-parse", "main")
    head = commit("docs/ci.md")
    run = travis_checkout(repo, "push", TRAVIS_COMMIT=head)
    assert run.returncode == 0, run.stderr
    record = json.loads((repo / "evidence/checkout-evidence.json").read_text())
    assert (record["head_sha"], record["base_sha"], record["branch"]) == (head, base, "main")
    assert "No shipped plugin files changed" in run.stdout


def test_travis_build_id_cannot_replace_mac_results(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    args = ["--travis-build", "42"]
    assert verify(repo, linux, mac, *args).returncode != 0
    linux.write_text(json.dumps(dict(json.loads(linux.read_text()), workflow_id="travis:42")))
    assert verify(repo, linux, *args).returncode != 0
    assert verify(repo, linux, mac, *args).returncode == 0
    assert verify(repo, linux, mac, *args, "--full").returncode != 0


@pytest.fixture
def signer(tmp_path, monkeypatch):
    # ssh-keygen can consult the developer's agent even with an explicit fixture key.
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    key = tmp_path / "fixture"
    subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
                   check=True)
    allowed = tmp_path / "trusted" / "allowed_signers"
    allowed.parent.mkdir(mode=0o700)
    allowed.write_text("macos-verifier " + key.with_suffix(".pub").read_text())
    allowed.chmod(0o600)

    def sign(mac, namespace="swe-factory-macos-result-v1"):
        signature = Path(str(mac) + ".sig")
        data = subprocess.check_output(
            ["/usr/bin/ssh-keygen", "-q", "-Y", "sign", "-f", key, "-n", namespace],
            input=mac.read_bytes())
        signature.write_bytes(data)
        return signature

    return allowed, sign


def trusted_args(git, linux, allowed):
    linux.write_text(json.dumps(dict(json.loads(linux.read_text()), workflow_id="travis:42")))
    return ["--travis-build", "42", "--allowed-signers", str(allowed),
            "--pr-head", git("rev-parse", "HEAD"), "--pr-base", git("rev-parse", "origin/main")]


def test_signed_mac_result_authenticates_the_exact_bytes(checkout, signer, tmp_path):
    repo, git, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    allowed, sign = signer
    args = trusted_args(git, linux, allowed)
    assert verify(repo, linux, *args).returncode == 1
    assert verify(repo, linux, mac, *args).returncode == 1
    sign(mac)
    run = verify(repo, linux, mac, *args)
    assert run.returncode == 0 and "signature verified" in run.stdout, run.stderr
    assert verify(repo, linux, mac, *args, "--full").returncode == 1
    assert verify(repo, linux, mac, *args[:-2]).returncode != 0
    assert verify(repo, linux, mac, *args[2:]).returncode != 0
    for pos in (1, 5, 7):
        wrong = args.copy()
        wrong[pos] = "1" * 40
        assert verify(repo, linux, mac, *wrong).returncode == 1
    mac.write_bytes(mac.read_bytes() + b"\r\n")
    assert verify(repo, linux, mac, *args).returncode == 1
    sign(mac, "unrelated")
    assert verify(repo, linux, mac, *args).returncode == 1
    for field, value in (("base_sha", "1" * 40), ("head_sha", "2" * 40), ("result", "failed")):
        original = mac.read_bytes()
        mac.write_text(json.dumps(dict(json.loads(original), **{field: value})))
        sign(mac)
        assert verify(repo, linux, mac, *args).returncode == 1
        mac.write_bytes(original)


def test_signature_requires_external_trust_and_policy(checkout, signer, tmp_path):
    repo, git, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    allowed, sign = signer
    sign(mac)
    args = trusted_args(git, linux, allowed)
    local = repo / "allowed_signers"
    local.write_text(allowed.read_text())
    allowed.chmod(0o666)
    assert verify(repo, linux, mac, *args).returncode == 1
    allowed.chmod(0o600)
    other = tmp_path / "untrusted"
    subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", other], check=True)
    allowed.write_text("macos-verifier " + other.with_suffix(".pub").read_text())
    assert verify(repo, linux, mac, *args).returncode == 1
    allowed.write_text(local.read_text().replace("macos-verifier", "other"))
    assert verify(repo, linux, mac, *args).returncode == 1
    allowed.unlink()
    allowed.symlink_to(local)
    assert verify(repo, linux, mac, *args).returncode == 1
    assert verify(repo, linux, mac, *trusted_args(git, linux, local)).returncode == 1
    allowed.unlink()
    allowed.write_text(local.read_text())
    allowed.chmod(0o600)
    local_checker = repo / "check-macos-evidence.py"
    shutil.copy(CHECK.with_name(local_checker.name), local_checker)
    (repo / CHECK.name).write_text("raise RuntimeError('PR code was executed')")
    run = verify(repo, linux, mac, *args, checker=local_checker)
    assert run.returncode == 1 and "outside" in run.stderr


def test_unsigned_optional_change_still_requires_current_pr_pins(checkout, signer, tmp_path):
    repo, git, _ = checkout
    linux, _ = artifacts(checkout, tmp_path, "docs/ci.md")
    args = trusted_args(git, linux, signer[0])
    assert verify(repo, linux, *args).returncode == 0
    assert verify(repo, linux, *args, "--full").returncode == 1
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert verify(repo, linux, *args).returncode == 1


@pytest.fixture
def live_check(checkout, signer, tmp_path, monkeypatch, request):
    repo, git, _ = checkout
    linux, mac = artifacts(checkout, tmp_path, getattr(request, "param", "payload/factory/bin/factory"))
    allowed, sign = signer
    sign(mac)
    args = trusted_args(git, linux, allowed) + ["--github-pr", "7"]
    slug = "goodwiins/swe-factory"
    head, base = git("rev-parse", "HEAD"), git("rev-parse", "origin/main")
    pr = dict(number=7, state="open", head=dict(ref="topic", sha=head, repo=dict(full_name=slug)),
              base=dict(ref="main", sha=base, repo=dict(full_name=slug)))
    main = dict(ref="refs/heads/main", object=dict(type="commit", sha=base))
    green = dict(app=dict(id=67), head_sha=head, status="completed", conclusion="success",
                 pull_requests=[json.loads(json.dumps(pr))])
    run = dict(green, id=8, name="Travis CI - Pull Request", external_id="42", check_suite=dict(id=11),
               details_url=f"https://app.travis-ci.com/github/{slug}/builds/42", completed_at="2026-01-02T00:00:00Z")
    checks = dict(total_count=1, check_runs=[run])
    suite = dict(green, id=11, repository=dict(full_name=slug), head_branch="topic")
    routes = {
        "pulls/7": pr, "git/ref/heads/main": main,
        f"commits/{head}/check-runs?check_name=Travis%20CI%20-%20Pull%20Request&app_id=67&filter=latest": checks,
        "check-suites/11": suite,
    }
    gh = tmp_path / "gh"
    gh.write_text(f"""#!{sys.executable} -I
import json, sys
from pathlib import Path
assert sys.argv[1:5] == ["api", "--hostname", "github.com", "--method"]
root = Path(__file__).parent
assert Path.cwd() != root / "repo"
assert sys.argv[-1].startswith("repos/{slug}/")
route = sys.argv[-1].split("/", 3)[3]
method = sys.argv[5]
if method != "GET":
    assert sys.argv[6:-1] == ["--input", "-"]
    body = json.load(sys.stdin)
    with (root / "writes").open("a") as log:
        print(json.dumps([method, route, body]), file=log)
    reply = dict(id=99, app=dict(id=1234), name="macOS/trusted", head_sha="{head}",
                 external_id="pr:7:base:{base}:travis:42")
    reply.update(body)
    override = root / method
    if override.exists():
        replacement = json.loads(override.read_text())
        if replacement is None:
            sys.exit(1)
        reply.update(replacement)
    print(json.dumps(reply))
    sys.exit(0)
assert len(sys.argv) == 7
calls = root / "calls"
prior = calls.read_text().splitlines() if calls.exists() else []
with calls.open("a") as log:
    print(route, file=log)
reply = json.loads((root / "responses").read_text())[prior.count(route)][route]
print(json.dumps(reply))
""")
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    def check(after=None, *, publish=None, omit_mac=False, full=False):
        (tmp_path / "calls").unlink(missing_ok=True)
        (tmp_path / "writes").unlink(missing_ok=True)
        (tmp_path / "responses").write_text(json.dumps([routes, routes if after is None else after]))
        options = args.copy()
        if publish is not None:
            options.extend(["--publish-check", publish])
        if full:
            options.append("--full")
        return verify(repo, linux, *([] if omit_mac else [mac]), *options)

    return check, routes, linux


def writes(tmp_path):
    path = tmp_path / "writes"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize("live_check,optional", [
    ("payload/factory/bin/factory", False), ("docs/ci.md", True),
], indirect=["live_check"])
def test_publish_only_verified_result_for_pinned_head(live_check, tmp_path, optional):
    check, routes, _ = live_check
    result = check(publish="1234", omit_mac=optional)
    assert result.returncode == 0, result.stderr
    start, finish = writes(tmp_path)
    pr = routes["pulls/7"]
    assert start == ["POST", "check-runs", {
        "head_sha": pr["head"]["sha"], "name": "macOS/trusted", "status": "in_progress",
        "external_id": f"pr:7:base:{pr['base']['sha']}:travis:42",
    }]
    assert finish[:2] == ["PATCH", "check-runs/99"]
    assert finish[2]["conclusion"] == "success" and finish[2]["status"] == "completed"
    assert (tmp_path / "calls").read_text().splitlines() == list(routes) * 2
    assert "macOS/trusted" in result.stdout


@pytest.mark.parametrize("problem", ["missing", "unsigned", "insufficient", "failed", "stale", "replaced"])
def test_bad_evidence_completes_check_as_failure(live_check, signer, tmp_path, problem):
    check, routes, _ = live_check
    mac = tmp_path / "macos-result.json"
    after = json.loads(json.dumps(routes))
    if problem == "unsigned":
        mac.with_suffix(".json.sig").unlink()
    if problem == "failed":
        mac.write_text(json.dumps(dict(json.loads(mac.read_text()), result="failed")))
        signer[1](mac)
    if problem == "stale":
        after["git/ref/heads/main"]["object"]["sha"] = "a" * 40
    if problem == "replaced":
        next(v for v in after.values() if "check_runs" in v)["check_runs"][0]["id"] += 1
    result = check(after, publish="1234", omit_mac=problem == "missing", full=problem == "insufficient")
    assert result.returncode == 1 and not result.stdout
    start, finish = writes(tmp_path)
    assert start[2]["status"] == "in_progress"
    assert finish[:2] == ["PATCH", "check-runs/99"]
    assert finish[2]["conclusion"] == "failure"
    assert str(tmp_path) not in json.dumps(finish)


@pytest.mark.parametrize("override", [
    {"app": {"id": 67}}, {"head_sha": "a" * 40}, {"id": True}, {"external_id": "wrong"},
    {"name": "other"}, {"status": "completed"},
])
def test_no_success_write_to_unexpected_check(live_check, tmp_path, override):
    check, _, _ = live_check
    (tmp_path / "POST").write_text(json.dumps(override))
    result = check(publish="1234")
    assert result.returncode == 1 and not result.stdout
    assert [method for method, _, _ in writes(tmp_path)] == ["POST"]


def test_publish_needs_live_pins_and_dedicated_app(live_check, tmp_path):
    check, routes, linux = live_check
    assert verify(tmp_path / "repo", linux, "--publish-check", "1234").returncode != 0
    for app in ("0", "-1", "67", "15368", "invalid"):
        assert check(publish=app).returncode != 0
        assert not writes(tmp_path)
    routes["pulls/7"]["state"] = "closed"
    assert check(publish="1234").returncode != 0
    assert not writes(tmp_path)


def test_queued_travis_explains_why_publication_waits(live_check, tmp_path):
    check, routes, _ = live_check
    run = next(v for v in routes.values() if "check_runs" in v)["check_runs"][0]
    run.update(status="queued", completed_at=None, conclusion=None)
    result = check(publish="1234")
    assert result.returncode == 1 and "Travis PR check is queued" in result.stderr
    assert not writes(tmp_path)


@pytest.mark.parametrize("method,override", [
    ("POST", None), ("PATCH", None), ("PATCH", {"id": 100}), ("PATCH", {"conclusion": "failure"}),
])
def test_publish_requires_delivery_confirmation(live_check, tmp_path, method, override):
    check, _, _ = live_check
    (tmp_path / method).write_text(json.dumps(override))
    result = check(publish="1234")
    assert result.returncode == 1 and not result.stdout and "Traceback" not in result.stderr
    assert len(writes(tmp_path)) == (1 if method == "POST" else 2)


def test_staged_ruleset_binds_both_apps_to_current_main(checkout, tmp_path):
    repo, _, _ = checkout
    result = verify(repo, "--print-ruleset", "1234")
    assert result.returncode == 0, result.stderr
    policy = json.loads(result.stdout)
    assert policy["enforcement"] == "disabled" and policy["target"] == "branch"
    assert policy["conditions"] == {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}
    assert not policy["bypass_actors"]
    pull, required = policy["rules"]
    assert pull["type"] == "pull_request"
    assert required["type"] == "required_status_checks"
    params = required["parameters"]
    assert params["strict_required_status_checks_policy"] is True
    assert params["required_status_checks"] == [
        {"context": "Travis CI - Pull Request", "integration_id": 67},
        {"context": "macOS/trusted", "integration_id": 1234},
    ]
    for bad in ("-1", "0", "67", "15368"):
        assert verify(repo, "--print-ruleset", bad).returncode != 0
    assert verify(repo, "--print-ruleset", "1234", "evidence.json").returncode != 0
    assert not writes(tmp_path)


def test_live_pr_check_reads_twice_around_the_signed_evidence(live_check, tmp_path):
    check, routes, linux = live_check
    result = check()
    assert result.returncode == 0 and "signature verified" in result.stdout, result.stderr
    assert (tmp_path / "calls").read_text().splitlines() == list(routes) * 2
    assert not writes(tmp_path)
    linux.write_text(json.dumps(dict(json.loads(linux.read_text()), branch="different")))
    result = check()
    assert result.returncode == 1 and "source branch" in result.stderr
    assert (tmp_path / "calls").read_text().splitlines() == list(routes)


@pytest.mark.parametrize("change", [
    "closed", "fork", "stale-head", "stale-main", "missing", "multiple", "foreign-app",
    "wrong-build", "wrong-branch", "no-link", "failed", "in-progress", "rerun",
])
def test_live_pr_check_rejects_changed_or_ambiguous_results(live_check, change):
    check, routes, _ = live_check
    after = json.loads(json.dumps(routes))
    pr, main, checks, suite = after.values()
    run = checks["check_runs"][0]
    if change == "closed":
        pr["state"] = "closed"
    elif change == "fork":
        pr["head"]["repo"]["full_name"] = "fork/example"
    elif change == "stale-head":
        pr["head"]["sha"] = "1" * 40
    elif change == "stale-main":
        main["object"]["sha"] = "2" * 40
    elif change == "missing":
        checks.clear()
    elif change == "multiple":
        checks.update(total_count=2, check_runs=[run, run])
    elif change == "foreign-app":
        run["app"]["id"] = 99
    elif change == "wrong-build":
        run["external_id"] = "43"
    elif change == "wrong-branch":
        suite["head_branch"] = "main"
    elif change == "no-link":
        run["pull_requests"] = []
    elif change == "failed":
        run["conclusion"] = "failure"
    elif change == "in-progress":
        suite["status"] = "in_progress"
    elif change == "rerun":
        run["id"] += 1
    result = check(after)
    assert result.returncode == 1 and "Traceback" not in result.stderr and not result.stdout


@pytest.mark.parametrize(("event", "paths", "base", "macos"), [
    ("push", ["payload/factory/bin/factory", "README.md"], "before", "true"),
    ("push", ["README.md", "docs/ci.md"], "before", "false"),
    ("workflow_dispatch", ["payload/factory/bin/factory", "README.md"], "parent", "true"),
])
def test_a_run_on_main_does_not_hide_earlier_commits(checkout, tmp_path, event, paths, base, macos):
    """A push is compared with the tip before it. A manual run has no such
    tip and uses the first parent, so it always asks for the macOS jobs."""
    repo, git, commit = checkout
    before = git("rev-parse", "HEAD")
    for path in paths:
        commit(path)
    expected = before if base == "before" else git("rev-parse", "HEAD^")
    workflow = (CHECK.parents[1] / ".github" / "workflows" / "plugin.yml").read_text(encoding="utf-8")
    step = re.search(r"- name: Record the checkout and its base\n.*? run: \|\n(.*?)\n      - ", workflow, re.S).group(1)
    (repo / ".circleci").mkdir(exist_ok=True)
    shutil.copy(CHECK, repo / ".circleci")
    output = tmp_path / "output"
    env = {**os.environ, "GITHUB_EVENT_NAME": event, "GITHUB_REF": "refs/heads/main", "BRANCH": "main",
           "BEFORE": before if event == "push" else "", "GITHUB_REPOSITORY": "goodwiins/swe-factory",
           "GITHUB_RUN_ID": "1", "GITHUB_RUN_NUMBER": "1", "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(["bash", "-e", "-c", textwrap.dedent(step)], cwd=repo, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert output.read_text().splitlines() == [f"base={expected}", f"macos={macos}"]
