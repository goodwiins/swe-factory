"""Temporary shadow installer tree with simulated macOS account and ownership."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tools/install-owner-grant.py"


@pytest.fixture
def mac(tmp_path):
    spec = importlib.util.spec_from_file_location("install_owner", SCRIPT)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    installer.ROOT = tmp_path / "signer"
    installer.LEDGER = tmp_path / "ledger"
    installer.SOURCE = tmp_path / "source"
    installer.SOURCE.mkdir()
    for name in installer.TOOLS:
        (installer.SOURCE / name).write_text("synthetic " + name)

    # No directory service or privileged operations, even when run by root.
    owners = {}
    def token(path):
        path.lstat()
        return str(path.relative_to(tmp_path)).replace(".signer-install/", "signer/")

    installer.owner = lambda path: owners.get(token(path), 0)

    def chown(path, uid, gid, **kwargs):
        assert gid == -1 and path.is_relative_to(tmp_path)
        owners[token(path)] = uid

    installer.os = SimpleNamespace(chown=chown)
    account = {}
    installer.account = account

    def dscl(action, path, *args):
        if action == "-list":
            assert path == "/Users"
            return "_factorysign\n" if account else ""
        assert path == "/Users/_factorysign"
        if action == "-read":
            return args[0] + ": " + account[args[0]] + "\n"
        if action == "-create":
            account[args[0]] = args[1]
        else:
            assert action == "-delete"
            account.clear()

    installer.dscl = dscl

    def lookup(value):
        if value == 499:  # occupied UID
            return SimpleNamespace(pw_name="unrelated")
        if "UniqueID" not in account:
            raise KeyError(value)
        return SimpleNamespace(pw_uid=int(account["UniqueID"]), pw_name="_factorysign",
                               pw_gid=int(account["PrimaryGroupID"]), pw_dir=account["NFSHomeDirectory"],
                               pw_shell=account["UserShell"])

    installer.pwd = SimpleNamespace(getpwnam=lookup, getpwuid=lookup)
    return installer


def test_install_repeat_restart_and_remove(mac):
    mac.manage("install")
    assert mac.account["UniqueID"] == "498" and mac.account["Password"] == "*"
    assert mac.account["UserShell"] == "/usr/bin/false"
    key = mac.ROOT / "private/owner"
    assert mac.owner(key) == mac.owner(key.parent) == mac.owner(mac.LEDGER) == 498
    assert mac.owner(mac.ROOT) == mac.owner(mac.ROOT / "allowed_signers") == 0
    identity, original = mac.account.copy(), key.read_bytes()
    pending = mac.LEDGER / ("pending-123-" + "a" * 64)
    pending.touch(mode=0o600)
    mac.os.chown(pending, 498, -1)
    mac.manage("check")
    mac.manage("install")
    assert pending.exists() and mac.account == identity and key.read_bytes() == original
    pending.unlink()
    mac.LEDGER.rmdir()
    with pytest.raises(ValueError, match="ledger"):
        mac.manage("check")
    mac.manage("install")
    mac.manage("check")
    assert not list(mac.LEDGER.iterdir()) and key.read_bytes() == original
    mac.manage("remove")
    mac.manage("remove")
    assert not mac.account and not mac.ROOT.exists() and not mac.LEDGER.exists()


@pytest.mark.parametrize("fault", ["account", "ledger", "publish"])
def test_interrupted_install_cannot_publish_and_can_roll_back(mac, monkeypatch, fault):
    def interrupt(*args):
        raise InterruptedError()

    with monkeypatch.context() as m:
        if fault == "account":
            real = mac.dscl

            def dscl(*args):
                if "UserShell" in args:
                    interrupt()
                return real(*args)

            m.setattr(mac, "dscl", dscl)
        elif fault == "ledger":
            def partial_ledger(uid):
                mac.LEDGER.mkdir(mode=0o700)
                interrupt()

            m.setattr(mac, "provision_ledger", partial_ledger)
        else:
            m.setattr(mac, "verify", interrupt)
        with pytest.raises(InterruptedError):
            mac.manage("install")
    assert not mac.ROOT.exists() and mac.account
    with pytest.raises(ValueError, match="incomplete"):
        mac.manage("install")
    mac.manage("remove")
    assert not mac.account and not mac.LEDGER.exists()
    mac.manage("install")
    mac.manage("check")


@pytest.mark.parametrize("fault", ["link", "mode", "ledger", "trust", "tool", "account", "unexpected"])
def test_unsafe_install_is_neither_repaired_nor_removed(mac, fault):
    mac.manage("install")
    key = mac.ROOT / "private/owner"
    if fault == "link":
        key.rename(mac.SOURCE / "key")
        key.symlink_to(mac.SOURCE / "key")
    elif fault == "mode":
        key.chmod(0o640)
    elif fault == "ledger":
        mac.os.chown(mac.LEDGER, 0, -1)
    elif fault == "trust":
        (mac.ROOT / "allowed_signers").write_text("untrusted")
    elif fault == "tool":
        mac.os.chown(mac.ROOT / "owner-launch", 498, -1)
    elif fault == "account":
        mac.account["GeneratedUID"] = "other"
    else:
        (mac.LEDGER / "other").touch()
    for action in ("install", "check", "remove"):
        with pytest.raises(ValueError):
            mac.manage(action)
    assert mac.account and key.exists()


def test_preexisting_account_is_never_adopted(mac):
    mac.account["GeneratedUID"] = "existing"
    for action in ("install", "check", "remove"):
        with pytest.raises(ValueError):
            mac.manage(action)
    assert mac.account == {"GeneratedUID": "existing"}
    assert not mac.ROOT.exists() and not mac.LEDGER.exists()

def test_interrupted_remove_checks_account_identity_on_retry(mac, monkeypatch):
    mac.manage("install")
    real = mac.dscl

    def stop(action, *args):
        if action == "-delete":
            raise InterruptedError()
        return real(action, *args)

    with monkeypatch.context() as m:
        m.setattr(mac, "dscl", stop)
        with pytest.raises(InterruptedError):
            mac.manage("remove")
    original = mac.account["GeneratedUID"]
    mac.account["GeneratedUID"] = "replacement"
    with pytest.raises(ValueError, match="different signer"):
        mac.manage("remove")
    mac.account["GeneratedUID"] = original
    mac.manage("remove")
    assert not mac.account


def test_check_removed_requires_successful_path_inspection(mac, monkeypatch):
    lstat = Path.lstat

    def inspect(path):
        if path == mac.LEDGER:
            raise OSError("cannot inspect ledger")
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", inspect)
    with pytest.raises(OSError, match="cannot inspect ledger"):
        mac.manage("check-removed")


@pytest.mark.parametrize("residue", ["none", "account", "tree", "stage", "ledger"])
def test_check_removed_is_read_only(mac, residue):
    if residue == "none":
        mac.manage("check-removed")
        assert not mac.account and not mac.ROOT.exists() and not mac.LEDGER.exists()
        return
    stage = mac.ROOT.with_name("." + mac.ROOT.name + "-install")
    if residue == "account":
        mac.account["GeneratedUID"] = "existing"
    elif residue == "tree":
        mac.ROOT.mkdir()
    elif residue == "stage":
        stage.mkdir()
    else:
        mac.LEDGER.symlink_to(mac.ROOT)  # a dangling link still counts
    with pytest.raises(ValueError, match="remains"):
        mac.manage("check-removed")
    assert bool(mac.account) == (residue == "account")
    assert mac.ROOT.exists() == (residue == "tree")
    assert stage.exists() == (residue == "stage")
    assert mac.LEDGER.is_symlink() == (residue == "ledger")


def test_documented_synthetic_request_matches_the_signer():
    import ast
    import json

    # Parse only the literal. Never execute a runbook or open a terminal.
    guide = SCRIPT.parents[1] / "docs/owner-signer-install.md"
    block = guide.read_text().split("/usr/bin/python3 -IS - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    tree = ast.parse(block)
    request = next(ast.literal_eval(node.value) for node in tree.body
                   if isinstance(node, ast.Assign) and node.targets[0].id == "expected")
    spec = importlib.util.spec_from_file_location("owner_grant", SCRIPT.with_name("owner-grant.py"))
    signer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(signer)
    assert json.loads(signer.operation(request)) == request
    assert request["argv"] == ["resolve", "Synthetic.1", "--waive", "pr_review", "--to", "approve"]
