#!/usr/bin/python3 -IS
"""GOO-1116. Inactive signer-side prototype for job-scoped F resolve grants."""

import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path("/private/var/db/swe-factory-owner")
PRIVATE = ROOT / "private"
ALLOWED = ROOT / "allowed_signers"
LEDGER = Path("/private/var/run/swe-factory-owner")
NAMESPACE = "swe-factory-resolve-shadow-v2"
TTL = 60
KEYGEN = "/usr/bin/ssh-keygen"


def check_installation():
    """The checkout and the operator account cannot act as the signer."""
    uid = os.geteuid()
    if (sys.platform != "darwin" or not sys.flags.isolated or not sys.flags.no_site
            or not uid or pwd.getpwuid(uid).pw_name != "_factorysign"
            or Path(__file__) != ROOT / "owner-grant.py"):
        raise ValueError("requires the installed signer and its dedicated account")
    for path, owner, kind, mask in (
        (ROOT, 0, stat.S_ISDIR, 0o022), (Path(__file__), 0, stat.S_ISREG, 0o022),
        (ALLOWED, 0, stat.S_ISREG, 0o022), (PRIVATE, uid, stat.S_ISDIR, 0o077),
        (PRIVATE / "owner", uid, stat.S_ISREG, 0o077),
        (LEDGER, uid, stat.S_ISDIR, 0o077),
    ):
        check_path(path, owner, kind, mask)


def check_path(path, owner, kind, mask):
    info = path.lstat()
    if info.st_uid != owner or not kind(info.st_mode) or info.st_mode & mask:
        raise ValueError("unsafe signer installation")


def operation(request):
    fields = {"argv", "repo", "job", "linear", "phase", "rev", "head", "state_sha256", "details"}
    if not isinstance(request, dict) or set(request) != fields:
        raise ValueError("incomplete resolve context")
    for field, pattern in (("job", r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}"),
                           ("repo", r"[a-z0-9][a-z0-9-]{0,39}"), ("linear", r"[A-Z][A-Z0-9]{0,9}-[0-9]{1,9}"),
                           ("head", r"[0-9a-f]{40}"), ("state_sha256", r"[0-9a-f]{64}")):
        if not isinstance(request[field], str) or not re.fullmatch(pattern, request[field]):
            raise ValueError(f"invalid {field}")
    for field in ("argv", "details"):
        items = request[field]
        if not isinstance(items, list) or not items or not all(isinstance(s, str) and s for s in items):
            raise ValueError(f"invalid {field}")
    # Factory strips a matching --repo before dispatch. Keep the raw argv in
    # the signed context so adding or removing that prefix changes the grant.
    argv = request["argv"]
    if argv[:2] == ["--repo", request["repo"]]:
        argv = argv[2:]
    if (argv[:2] != ["resolve", request["job"]] or request["phase"] != "escalated"
            or type(request["rev"]) is not int or request["rev"] < 0):
        raise ValueError("invalid resolve operation")
    text = json.dumps(request, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    if len(text) > 8192:
        raise ValueError("oversized resolve operation")
    return text


def boot_session():
    """Use the local kernel identity, never a value from the grant or disk."""
    raw = subprocess.check_output(
        ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], env={}, timeout=5)
    boot = uuid.UUID(raw.decode("ascii").strip())
    if not boot.int:
        raise ValueError("missing boot session")
    return boot.hex


def message(context, nonce, issued):
    fields = [NAMESPACE, boot_session(), nonce, issued, context]
    return json.dumps(fields, separators=(",", ":")).encode("ascii")


def pending(nonce, issued):
    return LEDGER / f"pending-{issued}-{nonce}"


def prune_expired(now):
    # Only remove. Concurrent redemption or another cleanup can win the unlink.
    for path in LEDGER.iterdir():
        match = re.fullmatch(r"pending-([0-9]{1,20})-[0-9a-f]{64}", path.name)
        if match and now >= int(match[1]) + TTL:
            path.unlink(missing_ok=True)


def issue(request, confirm):
    context = operation(request)
    if not confirm(context):
        raise ValueError("shadow request refused")
    nonce, issued = secrets.token_hex(32), int(time.time())
    prune_expired(issued)
    signature = subprocess.check_output(
        [KEYGEN, "-q", "-Y", "sign", "-n", NAMESPACE, "-f", PRIVATE / "owner"],
        input=message(context, nonce, issued), env={}, timeout=10)
    # Only the issuer can create a pending grant. Losing it revokes the grant.
    pending(nonce, issued).touch(mode=0o600, exist_ok=False)
    return {"nonce": nonce, "issued": issued, "signature": signature.decode("ascii")}


def redeem(request, grant):
    """Verify the independently supplied current operation, then redeem at the signer."""
    context = operation(request)
    if not isinstance(grant, dict) or set(grant) != {"nonce", "issued", "signature"}:
        raise ValueError("invalid grant")
    nonce, issued, signature = grant["nonce"], grant["issued"], grant["signature"]
    if (not isinstance(nonce, str) or not re.fullmatch("[a-f0-9]{64}", nonce)
            or type(issued) is not int or not isinstance(signature, str)):
        raise ValueError("invalid grant")
    with tempfile.NamedTemporaryFile(dir=PRIVATE) as temp:
        temp.write(signature.encode("ascii"))
        temp.flush()
        verified = subprocess.run(
            [KEYGEN, "-Y", "verify", "-n", NAMESPACE, "-I", "owner", "-f", ALLOWED, "-s", temp.name],
            input=message(context, nonce, issued), env={}, capture_output=True, timeout=10)
    if verified.returncode:
        raise ValueError("invalid signature or changed operation")
    if not 0 <= int(time.time()) - issued < TTL:
        raise ValueError("grant expired or dated in the future")
    # The rename is the claim: on APFS, several concurrent unlinks of one file can
    # all succeed. No grant is signed for the new name, so a crash before the
    # delete leaves a file that nobody can redeem and that expires like the rest.
    claimed = pending(secrets.token_hex(32), issued)
    try:
        pending(nonce, issued).rename(claimed)
    except FileNotFoundError:
        raise ValueError("unknown or already redeemed grant") from None
    claimed.unlink(missing_ok=True)


def preview(context):
    digest = hashlib.sha256(context.encode("ascii")).hexdigest()
    with open("/dev/tty", "r+b", buffering=0) as tty:
        text = f"Shadow resolve request: {context}\nSHA-256 {digest}\nType confirm to sign this preview: ".encode("ascii")
        return tty.write(text) == len(text) and tty.readline(10) == b"confirm\n"


def console_owner():
    """The owner runs this installed command directly under sudo, never setuid."""
    if (sys.platform != "darwin" or not sys.flags.isolated or not sys.flags.no_site
            or os.getuid() != 0 or os.geteuid() != 0 or Path(__file__) != ROOT / "owner-grant.py"):
        raise ValueError("requires the installed owner signer launcher")
    uid = os.stat("/dev/console").st_uid
    if not uid or os.environ.get("SUDO_UID") != str(uid):
        raise ValueError("requires the console owner")
    check_path(ROOT, 0, stat.S_ISDIR, 0o022)
    for path in (Path(__file__), ROOT / "owner-launch"):
        check_path(path, 0, stat.S_ISREG, 0o022)
    return pwd.getpwuid(uid)


def authenticate(owner, context):
    # No auth token, caller-supplied digest, or persistent authorization cache.
    data = context.encode("ascii")
    result = subprocess.run(
        [ROOT / "owner-launch"], input=data, env={}, cwd="/", timeout=TTL,
        user=owner.pw_uid, group=owner.pw_gid, extra_groups=[], capture_output=True)
    return result.returncode == 0 and result.stdout == hashlib.sha256(data).hexdigest().encode("ascii")


def become_signer():
    signer = pwd.getpwnam("_factorysign")
    if not signer.pw_uid:
        raise ValueError("invalid signer")
    os.setgroups([])
    os.setgid(signer.pw_gid)
    os.setuid(signer.pw_uid)
    check_installation()


def launch(request):
    owner = console_owner()
    context = operation(request)
    if any(arg == "--note" or arg.startswith("--note=") for arg in request["argv"]):
        if len([line for line in request["details"] if re.fullmatch("note sha256 [0-9a-f]{64}", line)]) != 1:
            raise ValueError("missing or ambiguous note digest")
    started = time.monotonic()
    if not preview(context) or not authenticate(owner, context) or console_owner() != owner:
        raise ValueError("owner confirmation refused")
    become_signer()
    return issue(request, lambda current: current == context and time.monotonic() - started < TTL)


def unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate JSON field")
    return row


def main():
    data = sys.stdin.buffer.read(65537)
    if len(data) > 65536:
        raise ValueError("oversized request")
    entry = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
    if sys.argv[1:] == ["issue"]:
        print(json.dumps(launch(entry)))
    elif (sys.argv[1:] == ["redeem"] and isinstance(entry, dict)
          and set(entry) == {"expected", "grant"}):
        check_installation()
        redeem(entry["expected"], entry["grant"])
    else:
        raise ValueError("expected issue or redeem and matching JSON input")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, RecursionError, subprocess.SubprocessError) as error:
        sys.exit(f"owner signer refused: {error}")
