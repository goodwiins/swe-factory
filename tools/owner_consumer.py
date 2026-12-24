"""Inactive consumer for one isolated, trusted Factory dispatcher. No CLI or installation."""
from dataclasses import dataclass, replace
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


def _shared_doc(engine, target, node, prefix):
    doc = engine.LinearStore._doc(node, prefix)
    if (not doc or doc != node["metadata"] or doc["id"] != target.job
            or engine.job_repo(doc) != target.repo or doc.get("linear") != target.identifier
            or type(doc.get("rev")) is not int or doc["rev"] != target.revision
            or doc.get("write_token") != target.write_token):
        raise ValueError("stale or misbound shared state")
    return doc


def _message(target, doc):
    return canonical([{"id": target.attachment, "url": target.url, "metadata": doc}, target.relation()])


def _verify(message, signature, allowed_signers):
    if not isinstance(signature, str) or not 0 < len(signature) <= 8192:
        raise ValueError("invalid shared signature")
    trust = Path(allowed_signers).lstat()
    if (not stat.S_ISREG(trust.st_mode) or trust.st_nlink != 1 or trust.st_mode & 0o022
            or trust.st_uid not in (0, os.geteuid())):
        raise ValueError("unsafe shared state trust file")
    with tempfile.NamedTemporaryFile() as temp:
        temp.write(signature.encode("ascii"))
        temp.flush()
        result = subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "verify", "-n", STATE_NAMESPACE, "-I", "owner",
             "-f", allowed_signers, "-s", temp.name], input=message,
            capture_output=True, timeout=10, env={})
    if result.returncode:
        raise ValueError("invalid shared signature")


def read_state(engine, target, reader, allowed_signers):
    """Read independently, without caching or accepting an expected document from the caller."""
    return _read_state(engine, target, reader, allowed_signers, engine.STORE)


def _read_state(engine, target, reader, allowed_signers, writer):
    profile = engine.profile_values(target.repo)
    prefix = profile["JOB_URL"]
    if (target.url != prefix + target.job or target.github != profile["GH_REPO"]
            or reader is engine.STORE or reader is writer):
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
    doc = _shared_doc(engine, target, node, prefix)
    signature = doc.pop("shadow_signature", None)
    _verify(_message(target, doc), signature, allowed_signers)
    doc["shadow_signature"] = signature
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
                or not set(self.waivers) <= {"pr_review", "screenshots", "verify_ok", "security"}):
            raise ValueError("unsupported resolve waiver")
        args = ["--repo", self.target.repo] if self.explicit_repo else []
        args.extend(["resolve", self.target.job, "--waive", ",".join(self.waivers), "--to", "approve"])
        if self.note is not None:
            if not self.note.is_absolute():
                raise ValueError("expected a trusted absolute note path")
            args.extend(["--note", str(self.note)])
        return args

    def review_lines(self, engine, doc):
        """Bind the signed verdict and the complete local finding to the preview."""
        if "security" not in self.waivers:
            return []
        rnd = str(doc.get("round"))
        try:
            recorded = doc["verdicts"][rnd]["security"]
            lenses = doc["lenses_round"][rnd]
        except (KeyError, TypeError) as exc:
            raise ValueError("missing security review record") from exc
        if (not rnd.isascii() or not rnd.isdigit() or not isinstance(lenses, list)
                or lenses.count("security") != 1 or not isinstance(recorded, dict)
                or not isinstance(doc.get("waived") or {}, dict)
                or recorded.get("verdict") != "CHANGES" or recorded.get("head") != doc["pushed_head"]):
            raise ValueError("missing current security CHANGES verdict")
        job_fd = engine._artifact_job_fd(self.target.job)
        try:
            folder = engine._artifact_round_fd(job_fd, f"round-{rnd}")
            try:
                raw = engine._artifact_raw(folder, "review-security.md")
            finally:
                os.close(folder)
        finally:
            os.close(job_fd)
        # _artifact_raw returns a bounded prefix. Refuse possible truncation.
        if (not raw or len(raw) >= 4 * engine.DOC_MAX
                or engine._review_header_lines(raw.decode("utf-8").splitlines()) != (
                    "VERDICT: CHANGES", recorded["head"], recorded.get("base"))):
            raise ValueError("missing or changed security review")
        return [f"round {rnd} security CHANGES sha256 {digest(raw)}"]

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


class _SignedStore:
    """A single dispatch's shared-state adapter. Other store operations keep their native checks."""

    def __init__(self, consumer, expected, confirmed, journal):
        self.journal = journal
        self.consumer = consumer
        self.store = consumer.engine.STORE
        self.expected = expected
        self.current = expected["state_sha256"]
        self.signature = confirmed["shadow_signature"]
        self.cache = consumer.engine.write_local
        self.update_attempted = False

    def __getattr__(self, name):
        return getattr(self.store, name)

    def get(self, job, linear=None):
        target = self.consumer.checkpoint
        if job != target.job or linear not in (None, target.identifier):
            raise ValueError("unexpected shared target")
        doc = self.store.get(job, linear=target.identifier)
        if self.store._ids.get(job) != target.attachment or digest(canonical(doc)) != self.current:
            raise ValueError("unexpected shared read")
        return doc

    def write_local(self, data):
        # save_shared copies back the new revision and token, but leaves
        # the old signature in the working copy passed to write_local.
        data["shadow_signature"] = self.signature
        shared = {k: v for k, v in data.items() if k not in self.consumer.engine.LOCAL_FIELDS}
        if digest(canonical(shared)) != self.current:
            raise ValueError("unconfirmed cache contents")
        self.cache(data)

    def write(self, doc):
        owner = self.consumer
        engine, target = owner.engine, owner.checkpoint
        if (engine._OWNER_GRANT["job"] != self.grant_job or engine.STORE is not self
                or engine.sys.argv[1:] != self.expected["argv"]
                or engine.CTX.REPO_NAME != target.repo or engine.CTX.GH_REPO != target.github
                or engine.CTX.JOB_URL + target.job != target.url):
            raise ValueError("wrong shared write context")
        token = doc.get("write_token")
        if token == target.write_token:
            raise ValueError("reused shared write token")
        successor = replace(target, revision=target.revision + 1, write_token=token)
        candidate = _shared_doc(engine, successor, {"url": target.url, "metadata": doc}, engine.CTX.JOB_URL)
        # Subsequent native loads include the predecessor's signature.
        if candidate.pop("shadow_signature", None) != self.signature:
            raise ValueError("wrong predecessor signature")
        self._validate_change(candidate)
        message = _message(successor, candidate)
        signature = owner.sign_state(message)
        _verify(message, signature, owner.allowed_signers)
        candidate["shadow_signature"] = signature
        payload = canonical(candidate)
        # The signer can take time. Pin both copies again just before the update.
        before = _read_state(engine, target, owner.reader, owner.allowed_signers, self.store)
        if digest(canonical(before)) != self.current:
            raise ValueError("changed shared predecessor")
        self._before_publish(candidate)
        new_digest = digest(payload)
        with self.journal.updating(target, self.current, successor, new_digest):
            self.update_attempted = True
            self._publish(target, successor, payload)
        self.current = new_digest
        self.signature = signature
        owner.checkpoint = successor

    def _publish(self, target, successor, payload):
        owner = self.consumer
        engine = owner.engine
        try:
            receipt = owner.update(target, payload)
        except engine.LinearTransportError as exc:
            # save_shared may reconcile this exception by token. A missing
            # receipt must stop the entire dispatch, even if the write landed.
            raise ValueError("unconfirmed shared update") from exc
        expected = {"success": True, "attachment": {"id": target.attachment, "url": target.url,
                    "metadata": {"rev": successor.revision, "write_token": successor.write_token}}}
        if canonical(receipt) != canonical(expected):
            raise ValueError("wrong shared update receipt")
        after = _read_state(engine, successor, owner.reader, owner.allowed_signers, self.store)
        if canonical(after) != payload:
            raise ValueError("different signed successor")


class _ResolveStore(_SignedStore):
    def __init__(self, consumer, expected, confirmed, journal):
        super().__init__(consumer, expected, confirmed, journal)
        self.grant_job = consumer.plan.target.job
        self.waivers = {key: canonical("waived:" + expected["head"] if key in consumer.plan.waivers
                                       else confirmed.get(key))
                        for key in (*consumer.engine.WAIVABLE, "waived")}
        self.round = confirmed.get("round")
        self.add_security = "security" in consumer.plan.waivers and not consumer.engine.lens_waived(
            confirmed, "security", expected["head"])
        self.note_digest = next((line.removeprefix("note sha256 ") for line in expected["details"]
                                 if line.startswith("note sha256 ")), "")

    def _validate_change(self, candidate):
        owner, engine = self.consumer, self.consumer.engine
        head = self.expected["head"]
        record = candidate.get("resolve") or {}
        if self.add_security:
            # The native dispatcher writes the waiver. Permit only its single
            # new entry, and keep the full record fixed on subsequent saves.
            entry = (candidate.get("waived") or {}).get("security")
            if (not engine.lens_waived(candidate, "security", head, self.round)
                    or set(entry) != {"by", "head", "round", "at"}
                    or not isinstance(entry["at"], str) or not engine.epoch(entry["at"])):
                raise ValueError("invalid security waiver")
            prior = json.loads(self.waivers["waived"]) or {}
            self.waivers["waived"] = canonical({**prior, "security": entry})
            self.add_security = False
        if (not isinstance(record, dict) or candidate.get("phase") not in ("escalated", "approve")
                or candidate.get("round") != self.round
                or candidate.get("pushed_head") != head or record.get("head") != head
                or record.get("waive") != list(owner.plan.waivers)
                or record.get("note_sha") != self.note_digest
                or any(canonical(candidate.get(k)) != value for k, value in self.waivers.items())):
            raise ValueError("unexpected resolve transition")

    def _before_publish(self, candidate):
        owner, engine = self.consumer, self.consumer.engine
        if any(line not in self.expected["details"] for line in owner.plan.review_lines(engine, candidate)):
            raise ValueError("security review changed before publication")


class ResolveConsumer:
    """All dependencies belong to the trusted process. Only apply's grant crosses into it."""

    def __init__(self, engine, plan, reader, allowed_signers, redeem, *, sign_state, update, checkpoints):
        self.engine = engine
        self.plan = plan
        self.reader = reader
        self.allowed_signers = allowed_signers
        self.redeem = redeem
        self.sign_state = sign_state
        self.update = update
        self.checkpoints = checkpoints
        self.checkpoint = checkpoints.load()

    def request(self):
        """Build the exact preview for the signer from independently verified inputs."""
        with self.checkpoints.locked() as journal:
            return self._request(journal)

    def _request(self, journal):
        target, state = journal.current()
        if self.plan.target != target:
            raise ValueError("stale resolve assignment")
        runtime = self.engine
        argv = self.plan.argv()
        doc = read_state(runtime, target, self.reader, self.allowed_signers)
        if digest(canonical(doc)) != state:
            raise ValueError("checkpoint metadata mismatch")
        head = doc.get("pushed_head")
        if not head or doc.get("phase") != "escalated":
            raise ValueError("expected an escalated job with a pushed head")
        details = ["factory " + shlex.join(argv),
                   f"job {target.job}: phase escalated, revision {target.revision}, pushed head {head}",
                   *self.plan.lines(head), *self.plan.review_lines(runtime, doc),
                   "dialog sha256 " + runtime.dialog_binding(doc),
                   f"github {target.github}", f"attachment {target.attachment} {target.url}",
                   f"issue {target.issue} team {target.team} project {target.project}"]
        return {"argv": argv, "job": target.job, "repo": target.repo, "linear": target.identifier,
                "phase": "escalated", "rev": target.revision, "head": head, "details": details,
                "state_sha256": state}

    def apply(self, grant):
        """Keep the native terminal gate and the grant check inside the same dispatch."""
        with self.checkpoints.locked() as journal:
            return self._apply(grant, journal)

    def _apply(self, grant, journal):
        runtime, target = self.engine, self.plan.target
        if (threading.active_count() != 1 or runtime._OWNER_GRANT["job"] is not None
                or target != self.checkpoint or not callable(self.sign_state) or not callable(self.update)
                or runtime.sys.argv[1:] != self.plan.argv() or not runtime.owner_terminal()):
            raise ValueError("expected an isolated owner resolve command")
        expected = self._request(journal)
        native, store, cache = runtime.is_owner, runtime.STORE, runtime.write_local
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
                    or not native(doc, *lines) or self._request(journal) != expected):
                raise ValueError("resolve refused or changed during owner confirmation")
            # The signer returns None only after successful atomic consumption.
            # Transport failures must raise, including any unconfirmed reply.
            if self.redeem(expected, grant) is not None:
                raise ValueError("unexpected redemption result")
            if self._request(journal) != expected:
                raise ValueError("resolve changed during redemption")
            runtime.STORE = _ResolveStore(self, expected, doc, journal)
            runtime.write_local = runtime.STORE.write_local
            spent = True
            return True

        # cmd_reopen restores its archive on OSError or SystemExit. Use that
        # rollback before a provider update. After an attempt, keep the archive
        # until the pending checkpoint and shared state are reconciled.
        class ReopenSaveError(OSError):
            pass

        class ReopenUpdateError(Exception):
            pass

        save = runtime.save

        def save_with_rollback(data, **kwargs):
            if not spent or data.get("phase") != "approve":
                return save(data, **kwargs)
            writer = runtime.STORE
            writer.update_attempted = False
            try:
                return save(data, **kwargs)
            except (Exception, KeyboardInterrupt, SystemExit) as exc:
                rolls_back = isinstance(exc, (OSError, SystemExit))
                if writer.update_attempted:
                    if rolls_back:
                        raise ReopenUpdateError() from exc
                elif not rolls_back:
                    raise ReopenSaveError() from exc
                raise

        # The dispatcher uses module globals. This private instance must be
        # dedicated to one command. Never install this in a shared runtime.
        runtime.is_owner, runtime.save = guarded, save_with_rollback
        try:
            runtime.dispatch(runtime.repo_flag(expected["argv"]))
            if not spent:
                raise ValueError("resolve did not check the grant")
        except (ReopenSaveError, ReopenUpdateError) as failure:
            raise failure.__cause__
        finally:
            runtime.save = save
            runtime.is_owner, runtime.STORE, runtime.write_local = native, store, cache
