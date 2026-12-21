"""Run one helper command in its own process on a fake factory home, for
test_read_only.py: `python ro_driver.py <spec.json>`.

The spec names the argv, the FakeLinear state (docs, comments, labels), an
optional forced write (`force`) and where to put the result: the exit code,
every Linear write FakeLinear saw, and its state afterwards. HOME must
already point at the fake home (the test sets it), so every path the helper
computes at import lies under it; the driver refuses to run otherwise.
FACTORY_BIN picks the helper copy, relative to bin/ (factory, or the untouched
../tests/reference/factory.pre-ro).
"""
import json
import os
import signal
import sys
from pathlib import Path

REAL_HOME = os.path.realpath(os.path.expanduser(os.environ.get("RO_REAL_HOME") or "/nonexistent"))
spec = json.loads(Path(sys.argv[1]).read_text())
home = os.path.realpath(str(Path.home()))
if home == REAL_HOME or not home.startswith(os.path.realpath(spec["tmp"]) + os.sep):
    sys.exit("ro_driver: HOME is not a fake home under the test's tmp folder")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_factory as T  # noqa: E402  (loads FACTORY_BIN under the fake HOME)

F = T.F
assert os.path.realpath(str(F.FACTORY)).startswith(home + os.sep), F.FACTORY


class RecLinear(T.FakeLinear):
    """FakeLinear that records every write, with comments and labels."""

    def backlog(self, team):
        return [{"identifier": "GOO-1", "title": "Fixture", "priority": 2,
                 "createdAt": "2026-12-01T00:00:00Z", "state": {"name": "Todo"},
                 "team": {"key": team}, "project": None, "children": {"nodes": []},
                 "labels": {"nodes": [], "pageInfo": {"hasNextPage": False}}}]

    def __init__(self, state):
        super().__init__()
        self.docs = state.get("docs") or {}
        self.notes = state.get("comments") or {}
        self.tags = state.get("labels") or {}
        self.calls = []

    def write(self, doc):
        self.calls.append(["write", doc.get("id")])
        return super().write(doc)

    def put_doc(self, linear, doc_id, title, content):
        self.calls.append(["put_doc", linear, title])
        return super().put_doc(linear, doc_id, title, content)

    def create_issue(self, title, body):
        self.calls.append(["create_issue", title])
        return super().create_issue(title, body)

    def comments(self, linear):
        self._check()
        return [dict(c) for c in self.notes.get(linear, [])]

    def issue_labels(self, linear):
        self._check()
        return list(self.tags.get(linear, []))

    def post_comment(self, linear, body, cid=None, marker=None):
        self._check()
        self.calls.append(["post_comment", linear, body])
        self.notes.setdefault(linear, []).append({"body": body, "createdAt": "2099-01-01T00:00:00Z"})
        return {"id": f"c-{len(self.calls)}"}

    def remove_label(self, linear, name):
        self._check()
        self.calls.append(["remove_label", linear, name])
        self.tags[linear] = [x for x in self.tags.get(linear, []) if x != name]
        return True


store = RecLinear(spec.get("store") or {})
F.STORE = store
F.SETTLE = 0

force = spec.get("force")
if force:
    j = spec.get("job")
    actions = {
        "file": lambda: (F.FACTORY / "forced.txt").write_text("x"),
        "append": lambda: open(F.FACTORY / "logs" / "a.log", "a").write("x"),
        "mkdir": lambda: (F.FACTORY / "newdir").mkdir(),
        "unlink": lambda: (F.FACTORY / "canaries.jsonl").unlink(),
        "rename": lambda: os.replace(F.FACTORY / "canaries.jsonl", F.FACTORY / "c2.jsonl"),
        "rmtree": lambda: __import__("shutil").rmtree(F.FACTORY / "logs"),
        "touch": lambda: os.utime(F.FACTORY / "canaries.jsonl"),
        "tempfile": lambda: __import__("tempfile").mkstemp(dir=str(F.FACTORY)),
        "linear": lambda: F.STORE.write({"id": j, "linear": "GOO-1"}),
        "comment": lambda: F.STORE.post_comment("GOO-1", "x"),
        "save": lambda: F.save(F.load(j)),
        "git": lambda: F.git("fetch", "origin"),
        "gitbranch": lambda: F.git("branch", "zzz"),
        "gh": lambda: F.gh("pr", "comment", "41", "-b", "x"),
        "kill": lambda: os.kill(os.getpid(), signal.SIGTERM),
        "shell": lambda: os.system("true"),
        "fifo": lambda: os.mkfifo(str(F.FACTORY / "fifo")),
        # fix round 4: a lock is state other runs see
        "flock": lambda: __import__("fcntl").flock(
            os.open(str(F.FACTORY / "canaries.jsonl"), os.O_RDONLY), __import__("fcntl").LOCK_EX),
    }
    F.cmd_stats = actions[force]

sys.argv = ["factory", *spec["argv"]]
code = 0
try:
    F.run()
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
finally:
    if hasattr(F, "READ_ONLY"):
        F.READ_ONLY = False  # the result file below is the driver's, not the helper's
    sys.stdout.flush()
    Path(spec["result"]).write_text(json.dumps({
        "code": code, "calls": store.calls, "docs": store.docs, "comments": store.notes,
        "labels": store.tags}))
sys.exit(0)
