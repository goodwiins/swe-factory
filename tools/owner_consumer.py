"""Inactive consumer for one isolated, trusted Factory dispatcher. No CLI or installation."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import tempfile
import threading
from typing import Optional

STATE_NAMESPACE = "swe-factory-shared-state-shadow-v1"
LOOKUP = """query($u:String!){
  attachmentsForURL(url:$u, first:2){
    nodes{id url metadata issue{id identifier team{id} project{id}}}
    pageInfo{hasNextPage}
  }
}"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Assignment:
    """From protected configuration and the writer's last confirmed checkpoint."""
    repo: str
    github: str
    job: str
    url: str
    attachment: str
    identifier: str
    issue: str
    team: str
    project: str
    revision: int
    write_token: str

    def __post_init__(self):
        if type(self.revision) is not int or self.revision < 0 or any(
                not isinstance(value, str) or not value.strip()
                for name, value in vars(self).items() if name != "revision"):
            raise ValueError("incomplete trusted assignment")

    def relation(self):
        return {"id": self.issue, "identifier": self.identifier,
                "team": {"id": self.team}, "project": {"id": self.project}}


def read_state(engine, target, reader, allowed_signers):
    """Read independently, without caching or accepting an expected document from the caller."""
    profile = engine.profile_values(target.repo)
    prefix = profile["JOB_URL"]
    if (target.url != prefix + target.job or target.github != profile["GH_REPO"]
            or reader is engine.STORE):
        raise ValueError("wrong job URL or missing independent reader")
    page = reader.gql(LOOKUP, {"u": target.url}).get("attachmentsForURL")
    nodes = engine.LinearStore._attachments(page)
    info = page.get("pageInfo")
    if len(nodes) != 1 or not isinstance(info, dict) or info.get("hasNextPage") is not False:
        raise ValueError("missing, ambiguous or partial attachment lookup")
    node = nodes[0]
    relation = node.get("issue")
    if (node["id"] != target.attachment or node.get("url") != target.url
            or relation != target.relation()):
        raise ValueError("attachment or issue mismatch")
    doc = engine.LinearStore._doc(node, prefix)
    if (not doc or doc != node["metadata"] or doc["id"] != target.job
            or engine.job_repo(doc) != target.repo or doc.get("linear") != target.identifier
            or type(doc.get("rev")) is not int or doc["rev"] != target.revision
            or doc.get("write_token") != target.write_token):
        raise ValueError("stale or misbound shared state")
    signature = doc.pop("shadow_signature", None)
    if not isinstance(signature, str) or not 0 < len(signature) <= 8192:
        raise ValueError("invalid shared signature")
    signed = {"id": node["id"], "url": node["url"], "metadata": doc}
    trust = Path(allowed_signers).lstat()
    if (not stat.S_ISREG(trust.st_mode) or trust.st_nlink != 1 or trust.st_mode & 0o022
            or trust.st_uid not in (0, os.geteuid())):
        raise ValueError("unsafe shared state trust file")
    with tempfile.NamedTemporaryFile() as temp:
        temp.write(signature.encode("ascii"))
        temp.flush()
        result = subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "verify", "-n", STATE_NAMESPACE, "-I", "owner",
             "-f", allowed_signers, "-s", temp.name], input=canonical([signed, relation]),
            capture_output=True, timeout=10, env={})
    # LinearStore.get retains the signature. Pin the same signed metadata
    # on both independent reads and in the digest shown for authorization.
    doc["shadow_signature"] = signature
    if result.returncode:
        raise ValueError("invalid shared signature")
    writer = engine.STORE
    if (canonical(doc) != canonical(writer.get(target.job, linear=target.identifier))
            or writer._ids.get(target.job) != target.attachment
            or writer.issue_id(target.identifier) != target.issue):
        raise ValueError("divergent writer state or destination")
    return doc


@dataclass(frozen=True)
class Resolve:
    target: Assignment
    waivers: tuple
    note: Optional[Path] = None
    explicit_repo: bool = False

    def argv(self):
        if (not isinstance(self.waivers, tuple) or not self.waivers
                or len(set(self.waivers)) != len(self.waivers)
                or not set(self.waivers) <= {"pr_review", "screenshots", "verify_ok"}):
            raise ValueError("unsupported resolve waiver")
        args = ["--repo", self.target.repo] if self.explicit_repo else []
        args.extend(["resolve", self.target.job, "--waive", ",".join(self.waivers), "--to", "approve"])
        if self.note is not None:
            if not self.note.is_absolute():
                raise ValueError("expected a trusted absolute note path")
            args.extend(["--note", str(self.note)])
        return args

    def lines(self, head):
        lines = [f"waive {', '.join(self.waivers)} on head {head}",
                 f"then: the Owner: answer on {self.target.identifier}, F answers, "
                 f"F reopen {self.target.job} --to approve, and factory-escalated off"]
        if self.note is not None:
            with os.fdopen(os.open(self.note, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ValueError("invalid note")
                note = f.read().decode("utf-8").strip()
            if not note:
                raise ValueError("empty note")
            lines.append("note sha256 " + digest(note.encode()))
        return lines


class ResolveConsumer:
    """All dependencies belong to the trusted process. Only apply's grant crosses into it."""

    def __init__(self, engine, plan, reader, allowed_signers, redeem):
        self.engine = engine
        self.plan = plan
        self.reader = reader
        self.allowed_signers = allowed_signers
        self.redeem = redeem

    def request(self):
        """Build the exact preview for the signer from independently verified inputs."""
        target = self.plan.target
        runtime = self.engine
        argv = self.plan.argv()
        doc = read_state(runtime, target, self.reader, self.allowed_signers)
        head = doc.get("pushed_head")
        if not head or doc.get("phase") != "escalated":
            raise ValueError("expected an escalated job with a pushed head")
        details = ["factory " + shlex.join(argv),
                   f"job {target.job}: phase escalated, revision {target.revision}, pushed head {head}",
                   *self.plan.lines(head), "dialog sha256 " + runtime.dialog_binding(doc),
                   f"github {target.github}", f"attachment {target.attachment} {target.url}",
                   f"issue {target.issue} team {target.team} project {target.project}"]
        return {"argv": argv, "job": target.job, "repo": target.repo, "linear": target.identifier,
                "phase": "escalated", "rev": target.revision, "head": head, "details": details,
                "state_sha256": digest(canonical(doc))}

    def apply(self, grant):
        """Keep the native terminal gate and the grant check inside the same dispatch."""
        runtime, target = self.engine, self.plan.target
        if (threading.active_count() != 1 or runtime._OWNER_GRANT["job"] is not None
                or runtime.sys.argv[1:] != self.plan.argv() or not runtime.owner_terminal()):
            raise ValueError("expected an isolated owner resolve command")
        expected = self.request()
        native = runtime.is_owner
        spent = False

        def guarded(doc, *lines):
            nonlocal spent
            if (doc.get("id") != target.job or runtime.CTX.REPO_NAME != target.repo
                    or runtime.CTX.GH_REPO != target.github or runtime.CTX.JOB_URL + target.job != target.url
                    or runtime.sys.argv[1:] != expected["argv"]):
                raise ValueError("wrong dispatch target")
            if spent:
                # The nested reopen uses the runtime's existing in-process grant.
                if runtime._OWNER_GRANT["job"] != target.job or not native(doc, *lines):
                    raise ValueError("unexpected nested operation")
                return True
            shared = {k: v for k, v in doc.items() if k not in runtime.LOCAL_FIELDS}
            if (digest(canonical(shared)) != expected["state_sha256"]
                    or [line for line in lines if line] != self.plan.lines(expected["head"])
                    or not native(doc, *lines) or self.request() != expected):
                raise ValueError("resolve refused or changed during owner confirmation")
            # The signer returns None only after successful atomic consumption.
            # Transport failures must raise, including any unconfirmed reply.
            if self.redeem(expected, grant) is not None:
                raise ValueError("unexpected redemption result")
            if self.request() != expected:
                raise ValueError("resolve changed during redemption")
            # The signature covers the old revision only. The protected
            # writer must sign and checkpoint the successor before reuse.
            del doc["shadow_signature"]
            spent = True
            return True

        # The dispatcher uses module globals. This private instance must be
        # dedicated to one command. Never install this in a shared runtime.
        runtime.is_owner = guarded
        try:
            runtime.dispatch(runtime.repo_flag(expected["argv"]))
            if not spent:
                raise ValueError("resolve did not check the grant")
        finally:
            runtime.is_owner = native
