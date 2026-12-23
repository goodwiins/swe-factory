"""GOO-1116 shadow protocol. Temporary keys only, never an installed signer."""
import concurrent.futures
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools/owner-grant.py"


@pytest.fixture
def signer(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("owner_grant", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    key = private / "owner"
    subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
                   env={"HOME": str(tmp_path)}, check=True)
    allowed = tmp_path / "allowed_signers"
    allowed.write_text("owner " + (private / "owner.pub").read_text())
    allowed.chmod(0o644)  # Match the installer's trust file regardless of the runner's umask.
    monkeypatch.setattr(module, "PRIVATE", private)
    monkeypatch.setattr(module, "ALLOWED", allowed)
    ledger = tmp_path / "run"
    ledger.mkdir(mode=0o700)
    monkeypatch.setattr(module, "LEDGER", ledger)
    check_output = subprocess.check_output

    def run(command, **kwargs):
        if command == ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"]:
            return b"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa\n"
        return check_output(command, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", run)
    return module


@pytest.fixture
def request_data():
    return {"argv": ["resolve", "j", "--waive", "pr_review", "--to", "approve"],
            "repo": "nous", "job": "j", "linear": "GOO-1", "phase": "escalated",
            "rev": 6, "head": "c" * 40, "state_sha256": "a" * 64,
            "details": ["waive pr_review on head " + "c" * 40]}


def test_edited_request_or_signature_cannot_redeem(signer, request_data):
    grant = signer.issue(request_data, lambda text: True)
    for field, value in (("argv", ["resolve", "j", "--waive", "screenshots", "--to", "approve"]),
                         ("job", "k"), ("repo", "other"), ("linear", "GOO-2"), ("rev", 7),
                         ("phase", "approve"), ("head", "d" * 40), ("state_sha256", "e" * 64),
                         ("details", ["waive another lens"])):
        with pytest.raises(ValueError):
            signer.redeem(dict(request_data, **{field: value}), grant)
    for field, value in (("signature", "bad"), ("nonce", "0" * 64), ("issued", grant["issued"] - 1)):
        with pytest.raises(ValueError, match="signature"):
            signer.redeem(request_data, dict(grant, **{field: value}))
    signer.redeem(request_data, grant)
    with pytest.raises(ValueError):
        signer.redeem(request_data, grant)


def test_concurrent_redemption_has_one_winner(signer, request_data):
    grant = signer.issue(request_data, lambda text: True)

    def consume(_):
        try:
            signer.redeem(request_data, grant)
            return True
        except ValueError:
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(consume, range(4))) == 1


def test_a_delete_that_succeeds_for_every_caller_cannot_redeem_twice(signer, request_data, monkeypatch):
    grant = signer.issue(request_data, lambda text: True)
    # APFS can report success to several concurrent unlink calls on one file.
    # The file that stays also stands for a crash between claim and delete.
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", lambda self, missing_ok=False: None)
        signer.redeem(request_data, grant)
        with pytest.raises(ValueError, match="redeemed"):
            signer.redeem(request_data, grant)
    left, = signer.LEDGER.iterdir()
    assert grant["nonce"] not in left.name
    monkeypatch.setattr(signer.time, "time", lambda: grant["issued"] + signer.TTL)
    signer.issue(request_data, lambda text: True)
    assert not left.exists()


def test_no_fallback_when_boot_identity_is_missing(signer, request_data, monkeypatch):
    monkeypatch.setattr(signer.subprocess, "check_output", lambda *args, **kwargs: b"")
    with pytest.raises(ValueError):
        signer.issue(request_data, lambda text: True)
    assert not list(signer.LEDGER.iterdir())


def test_only_the_original_boot_can_redeem_even_with_a_full_copy(
        signer, request_data, monkeypatch, tmp_path):
    grant = signer.issue(request_data, lambda text: True)
    # Simulate a second Mac with identical trust files, even a copy of run state.
    with monkeypatch.context() as m:
        for name in ("PRIVATE", "LEDGER"):
            clone = shutil.copytree(getattr(signer, name), tmp_path / "other" / name)
            m.setattr(signer, name, clone)
        m.setattr(signer, "boot_session", lambda: "b" * 32)
        with pytest.raises(ValueError, match="signature"):
            signer.redeem(request_data, grant)
    signer.redeem(request_data, grant)


def test_lost_response_then_installation_restore_cannot_replay(signer, request_data, tmp_path):
    grant = signer.issue(request_data, lambda text: True)
    snapshot = shutil.copytree(signer.PRIVATE, tmp_path / "backup")
    run_snapshot = shutil.copytree(signer.LEDGER, tmp_path / "run-backup")
    # The original consumer never sees the result.
    signer.redeem(request_data, grant)
    shutil.copytree(snapshot, signer.PRIVATE, dirs_exist_ok=True)
    with pytest.raises(ValueError, match="redeemed"):
        signer.redeem(request_data, grant)
    # A full system restore starts another boot, even on the same Mac.
    signer.LEDGER = run_snapshot
    signer.boot_session = lambda: "d" * 32
    with pytest.raises(ValueError, match="signature"):
        signer.redeem(request_data, grant)


def test_cleanup_only_revokes_stale_grants(signer, request_data, monkeypatch):
    now = 1000
    monkeypatch.setattr(signer.time, "time", lambda: now)
    old = signer.issue(request_data, lambda text: True)
    now += signer.TTL - 1
    recent = signer.issue(request_data, lambda text: True)
    assert len(list(signer.LEDGER.glob("pending-*"))) == 2
    unrelated = signer.LEDGER / "pending-1-unknown"
    unrelated.touch()
    now += 1
    current = signer.issue(request_data, lambda text: True)
    assert unrelated.exists()
    signer.redeem(request_data, recent)
    signer.redeem(request_data, current)
    now = old["issued"]  # Even a clock rollback cannot restore a cleaned grant.
    with pytest.raises(ValueError, match="redeemed"):
        signer.redeem(request_data, old)


def test_explicit_profile_is_checked_and_remains_part_of_the_signed_request(signer, request_data):
    explicit = dict(request_data, argv=["--repo", "nous", *request_data["argv"]])
    grant = signer.issue(explicit, lambda text: True)
    with pytest.raises(ValueError, match="signature"):
        signer.redeem(request_data, grant)
    with pytest.raises(ValueError, match="resolve"):
        signer.issue(dict(explicit, repo="other"), lambda text: True)
    signer.redeem(explicit, grant)


def test_context_respects_factory_profile_and_team_shapes(signer, request_data):
    operation = dict(request_data, repo="test-repo", linear="QA2-17")
    assert json.loads(signer.operation(operation)) == operation
    for invalid in (dict(operation, repo="bad.profile"), dict(operation, repo="r" * 41),
                    dict(operation, linear="A" * 11 + "-1"), dict(operation, linear="QA-1234567890")):
        with pytest.raises(ValueError):
            signer.operation(invalid)


def test_expiry_and_wrong_trust_anchor(signer, request_data, monkeypatch):
    grant = signer.issue(request_data, lambda text: True)
    monkeypatch.setattr(signer.time, "time", lambda: grant["issued"] + signer.TTL)
    with pytest.raises(ValueError, match="expired"):
        signer.redeem(request_data, grant)
    monkeypatch.setattr(signer.time, "time", lambda: grant["issued"])
    signer.ALLOWED.write_text("")
    with pytest.raises(ValueError, match="signature"):
        signer.redeem(request_data, grant)


def test_no_signing_after_refusal_or_invalid_request(signer, request_data):
    shown = []
    request_data["details"] = ["waive\n\x1b[2J"]
    with pytest.raises(ValueError, match="refused"):
        signer.issue(request_data, lambda text: shown.append(text))
    assert json.loads(shown[0]) == request_data and "\x1b" not in shown[0]
    for invalid in (dict(request_data, rev=True), dict(request_data, job="other"),
                    dict(request_data, head=None), dict(request_data, extra="unknown")):
        with pytest.raises(ValueError):
            signer.issue(invalid, lambda text: True)
    assert not list(signer.LEDGER.glob("pending-*"))


def test_source_cli_cannot_act_as_the_installed_signer(tmp_path):
    result = subprocess.run([sys.executable, "-IS", SCRIPT, "issue"], input="{}", capture_output=True,
                            text=True, env={"HOME": str(tmp_path)})
    assert result.returncode == 1 and "signer" in result.stderr and not result.stdout


def test_private_key_requires_the_right_owner_mode_and_file_type(signer):
    key = signer.PRIVATE / "owner"
    signer.check_path(key, os.getuid(), stat.S_ISREG, 0o077)
    with pytest.raises(ValueError):
        signer.check_path(key, os.getuid() + 1, stat.S_ISREG, 0o077)
    key.chmod(0o644)
    with pytest.raises(ValueError):
        signer.check_path(key, os.getuid(), stat.S_ISREG, 0o077)
    key.chmod(0o600)
    link = signer.PRIVATE / "link"
    link.symlink_to(key)
    with pytest.raises(ValueError):
        signer.check_path(link, os.getuid(), stat.S_ISREG, 0o077)


def test_signer_transport_uses_expected_context_and_private_redemption(signer, request_data, monkeypatch, capsys):
    monkeypatch.setattr(signer, "check_installation", lambda: None)
    monkeypatch.setattr(signer, "console_owner", lambda: "fixture")
    monkeypatch.setattr(signer, "authenticate", lambda owner, context: True)
    monkeypatch.setattr(signer, "become_signer", lambda: None)
    monkeypatch.setattr(signer, "preview", lambda text: True)

    def invoke(action, body):
        stream = SimpleNamespace(buffer=io.BytesIO(body.encode()))
        monkeypatch.setattr(signer, "sys", SimpleNamespace(stdin=stream, argv=["owner-grant", action]))
        signer.main()
        return capsys.readouterr().out

    with pytest.raises(ValueError, match="duplicate"):
        invoke("issue", '{"rev":3,' + json.dumps(request_data)[1:])
    grant = json.loads(invoke("issue", json.dumps(request_data)))
    pending = signer.pending(grant["nonce"], grant["issued"])
    assert pending.exists()
    request = json.dumps({"grant": grant, "expected": request_data})
    assert invoke("redeem", request) == ""
    assert not pending.exists()
    with pytest.raises(ValueError, match="redeemed"):
        invoke("redeem", request)


def test_real_resolve_in_the_isolated_runtime(tmp_path):
    subprocess.run([ROOT / "run-tests.sh", "--pytest-python", sys.executable,
                    ROOT / "tests/owner_grant_resolve.py"], cwd=tmp_path, check=True,
                   env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})


@pytest.mark.parametrize("case", ["cancel", "deny", "stale", "changed", "switched", "wrong-digest", "valid"])
def test_launcher_binds_fresh_auth_to_terminal_request(signer, request_data, monkeypatch, case):
    import hashlib

    request_data["argv"].extend(["--note", "fixture.md"])
    owner = SimpleNamespace(pw_uid=501, pw_gid=20)
    monkeypatch.setattr(signer, "console_owner", lambda: owner)
    with pytest.raises(ValueError, match="note digest"):
        signer.launch(request_data)
    request_data["details"].append("note sha256 " + "f" * 64)
    shown = []
    monkeypatch.setattr(signer, "preview", lambda text: shown.append(text) or case != "cancel")
    monkeypatch.setattr(signer, "become_signer", lambda: None)
    clock = SimpleNamespace(monotonic=lambda: 1, time=signer.time.time)
    monkeypatch.setattr(signer, "time", clock)
    real_run = subprocess.run

    def run(argv, **kw):
        if argv != [signer.ROOT / "owner-launch"]:
            return real_run(argv, **kw)
        assert case != "cancel" and kw["user"] == 501 and kw["extra_groups"] == []
        assert kw["input"] == shown[0].encode() and json.loads(shown[0]) == request_data
        if case == "changed":
            request_data["rev"] += 1
        if case == "stale":
            clock.monotonic = lambda: 1 + signer.TTL
        if case == "switched":
            monkeypatch.setattr(signer, "console_owner", lambda: None)
        digest = hashlib.sha256(kw["input"]).hexdigest().encode()
        return SimpleNamespace(returncode=int(case == "deny"), stdout=b"" if case == "wrong-digest" else digest)

    monkeypatch.setattr(signer.subprocess, "run", run)
    if case == "valid":
        signer.redeem(request_data, signer.launch(request_data))
    else:
        with pytest.raises(ValueError, match="refused"):
            signer.launch(request_data)
        assert not list(signer.LEDGER.glob("pending-*"))
