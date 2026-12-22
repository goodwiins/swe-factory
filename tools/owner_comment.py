"""Inactive PR comment comparison for a dedicated test dispatcher and fake providers."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import threading
from unittest.mock import patch

from owner_consumer import Assignment, canonical, digest, read_state


@dataclass(frozen=True)
class CommentConsumer:
    engine: object
    target: Assignment
    path: Path
    checkpoints: object
    reader: object
    allowed_signers: Path
    github: object
    redeem: object
    explicit_repo: bool = False

    def argv(self):
        prefix = ["--repo", self.target.repo] if self.explicit_repo else []
        return [*prefix, "pr-comment", self.target.job, str(self.path)]

    def _snapshot(self, journal):
        """Reconstruct the command and compare the signed target with GitHub's current PR."""
        engine, target = self.engine, self.target
        assigned, state = journal.current()
        if (assigned != target or engine.CTX.REPO_NAME != target.repo
                or engine.CTX.GH_REPO != target.github or engine.CTX.JOB_URL + target.job != target.url
                or target.job.isdigit() or not self.path.is_absolute()):
            raise ValueError("wrong owner comment assignment")
        doc = read_state(engine, target, self.reader, self.allowed_signers)
        pr, head = str(doc.get("pr") or ""), doc.get("pushed_head")
        if (digest(canonical(doc)) != state or not pr or not head
                or not doc.get("branch") or not doc.get("phase")):
            raise ValueError("missing or changed comment target")
        with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("invalid comment file")
            raw = f.read()
        text = raw.decode("utf-8")
        if not any(engine.owner_prefixed(line) for line in text.splitlines()):
            raise ValueError("expected an owner comment")
        key = digest("\n".join((target.job, pr, head, text)).encode())[:24]
        marker = f"<!-- swe-factory-comment:{key} -->"
        body = text + ("" if text.endswith("\n") else "\n") + f"\n{marker}\n"
        view = engine.pr_view_checked(doc, pr, ("number", "headRefOid", "comments"))
        comments = view.get("comments")
        if (type(view.get("number")) is not int or str(view["number"]) != pr
                or view.get("headRefOid") != head or not isinstance(comments, list)
                or any(not isinstance(c, dict) or not isinstance(c.get("body"), str) for c in comments)):
            raise ValueError("changed PR or incomplete comment lookup")
        matches = [c for c in comments if marker in c["body"]]
        if matches and (len(matches) != 1 or matches[0]["body"] != body):
            raise ValueError("ambiguous comment marker")
        request = {"assignment": vars(target).copy(), "argv": self.argv(), "state_sha256": state,
                   "pr": pr, "branch": doc["branch"], "head": head, "phase": doc["phase"],
                   "text_sha256": digest(raw), "marker": marker, "body_sha256": digest(body.encode())}
        return request, matches

    @contextmanager
    def _isolated(self):
        if threading.active_count() != 1 or self.engine._OWNER_GRANT["job"] is not None:
            raise ValueError("expected a dedicated comment dispatcher")
        with self.engine.repo_ctx(self.target.repo), self.checkpoints.locked() as journal, \
                patch.object(self.engine, "gh", self.github):
            yield journal

    def request(self):
        """No approval is needed for a comment already present."""
        with self._isolated() as journal:
            request, matches = self._snapshot(journal)
            return None if matches else canonical(request)

    def apply(self, grant):
        engine = self.engine
        if not engine.owner_terminal() or engine.sys.argv[1:] != self.argv():
            raise ValueError("expected an isolated owner comment command")
        with self._isolated() as journal:
            self._dispatch(grant, journal)

    def _dispatch(self, grant, journal):
        engine, native = self.engine, self.engine.is_owner
        expected, existing = self._snapshot(journal)
        approved = attempted = False
        prefix = (expected["pr"], "--repo", self.target.github)

        def check(doc, *lines):
            nonlocal approved
            shared = {k: v for k, v in doc.items() if k not in engine.LOCAL_FIELDS}
            if (approved or existing or engine._OWNER_GRANT["job"] is not None
                    or digest(canonical(shared)) != expected["state_sha256"]
                    or lines != ("comment sha256 " + expected["text_sha256"],)
                    or engine.sys.argv[1:] != expected["argv"] or not native(doc, *lines)):
                raise ValueError("wrong native owner confirmation")
            approved = True
            return True

        def recheck():
            current, matches = self._snapshot(journal)
            if current != expected or engine.sys.argv[1:] != expected["argv"] or not engine.owner_terminal():
                raise ValueError("changed owner comment")
            return matches

        def transport(*args, **kwargs):
            nonlocal attempted
            if args[:6] == ("pr", "view", *prefix, "--json") and "input" not in kwargs:
                return self.github(*args, **kwargs)
            if (not approved or attempted or args != ("pr", "comment", *prefix, "--body-file", "-")
                    or not isinstance(kwargs.get("input"), str)
                    or digest(kwargs["input"].encode()) != expected["body_sha256"] or recheck()):
                raise ValueError("unexpected comment write")
            attempted = True
            if self.redeem(canonical(expected), grant) is not True or recheck():
                raise ValueError("unconfirmed approval or duplicate comment")
            result = self.github(*args, **kwargs)
            if result is None:
                raise ValueError("unconfirmed GitHub comment")
            if result.returncode == 0:
                matches = recheck()
                url = (result.stdout or "").strip()
                if not url or not matches or matches[0].get("url") != url:
                    raise ValueError("unconfirmed GitHub comment")
            return result

        # Preserve native scanning, duplicate handling, OS prompt and timeout mapping.
        with patch.object(engine, "is_owner", check), patch.object(engine, "gh", transport):
            engine.dispatch(engine.repo_flag(expected["argv"]))
            if not attempted and not recheck():
                raise ValueError("missing comment confirmation")
