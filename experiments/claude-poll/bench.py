"""Compare local helper work with an earlier source tree. No live commands or jobs."""
import argparse
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from io import StringIO
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace


def load(root, name, docs):
    loader = SourceFileLoader(name, str(root / "payload/factory/bin/factory"))
    helper = module_from_spec(spec_from_loader(name, loader))
    loader.exec_module(helper)
    helper.STORE = SimpleNamespace(list=lambda: docs)
    helper.READ_ONLY = True
    helper.par_mode = lambda: ("on", 2, None)
    helper.par_sample = lambda *a, **kw: None
    helper.par_usage = lambda sid: {"ok": True}
    helper.free_gb = lambda: 50
    pr = json.dumps({"state": "OPEN", "headRefName": "factory/example", "headRefOid": "d" * 40,
                     "headRepository": {"nameWithOwner": helper.CTX.GH_REPO},
                     "statusCheckRollup": [{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}]})
    helper.gh_pr = lambda *a, **kw: SimpleNamespace(returncode=0, stdout=pr)
    return helper


def fixture(home):
    docs = []
    for i in range(115):
        d = {"schema": 1, "id": f"example-{i}", "home": "test", "phase": "merged", "pr": i + 1}
        if i < 25:
            d.update(repo="swe-factory", phase="escalated", kind="SENSITIVE", escalated_stage="build")
        if i == 114:
            d.update(phase="pr-open", branch="factory/example", decision={"verdict": "APPROVE"}, hold="wait")
        folder = home / ".claude/factory/jobs" / d["id"]
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(json.dumps({"cache": d, "port": 4100}))
        if d["phase"] == "escalated":
            (folder / "decision.md").write_text("ESCALATE\nKIND: SENSITIVE\n\n## For the human\n"
                                                "Should the next build proceed after the required review "
                                                "and the final checks on the current revision have finished?\n")
        docs.append(d)
    return docs


def fake_pages(helper, docs):
    """Exercise both versions' real list readers against pre-serialized responses."""
    pages = {}
    for name, prefix in helper.job_urls():
        nodes = [{"id": d["id"], "url": prefix + d["id"], "metadata": d}
                 for d in docs if helper.job_repo(d) == name]
        pages[prefix] = {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}
    if len(pages) != 2 or sorted(len(p["nodes"]) for p in pages.values()) != [25, 90]:
        raise ValueError("expected the two shipped profiles")
    single = {prefix: json.dumps({"attachments": page}) for prefix, page in pages.items()}
    batch = json.dumps({f"r{i}": page for i, page in enumerate(pages.values())})
    requests = []

    def gql(query, variables):
        requests.append(1)
        if "p" in variables:
            return json.loads(single[variables["p"]])
        if [variables["p0"], variables["p1"]] != list(pages):
            raise ValueError("unexpected profiles")
        return json.loads(batch)

    helper.STORE = helper.LinearStore()
    helper.STORE.gql = gql
    return requests


def run(helper, *argv):
    output = StringIO()
    code = 0
    with redirect_stdout(output):
        try:
            helper.dispatch_next(list(argv))
        except SystemExit as exc:
            code = exc.code
    if code not in (0, 1):
        raise RuntimeError(f"unexpected exit {code}")
    return code, output.getvalue()


def compare(label, before, after, pairs=30):
    a, b = before(), after()
    if a != b:
        raise RuntimeError(f"{label} changed output")
    samples = [[], []]
    for i in range(pairs):
        for index in (i % 2, 1 - i % 2):
            fn = (before, after)[index]
            start = perf_counter_ns()
            value = fn()
            samples[index].append((perf_counter_ns() - start) / 1e6)
            if value != a:
                raise RuntimeError(f"unstable {label}")
    old, new = map(median, samples)
    print(f"{label:20} {old:8.3f} -> {new:7.3f} ms  {old / new:7.2f}x")


def cold_comparison(home, base, candidate, docs):
    """Include a new interpreter and source load per command, still offline."""
    env = dict(HOME=str(home), FACTORY_HOST="test", PATH="/usr/bin:/bin", CLAUDE_CODE_SESSION_ID="synthetic")
    child = """
import json, runpy, sys
from pathlib import Path
bench = runpy.run_path(sys.argv[1])
docs = json.load(sys.stdin)
helper = bench["load"](Path(sys.argv[2]), "trial", docs)
helper.READ_ONLY = False
bench["fake_pages"](helper, docs)
sys.argv = ["factory", *sys.argv[3:]]
helper.run()
"""
    data = json.dumps(docs)

    def call(root, *args):
        result = subprocess.run([sys.executable, "-ISB", "-c", child, str(Path(__file__).resolve()),
                                 str(root), *args], cwd=home, env=env, input=data,
                                capture_output=True, text=True, timeout=30)
        if result.returncode != (1 if args == ("chat-pending",) else 0):
            raise RuntimeError(f"unexpected exit {result.returncode}: {result.stderr[-400:]}")
        return json.loads(result.stdout)

    print("Fresh process medians, 15 alternating pairs, simulated services")
    compare("slot + chat-pending", lambda: {**call(base, "slot"), **call(base, "chat-pending")},
            lambda: call(candidate, "slot", "--with-pending"), pairs=15)
    checks = ("--read-only", "checks", "115", "--json")
    compare("PR checks", lambda: call(base, *checks), lambda: call(candidate, *checks), pairs=15)


def main(base, cold):
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        os.environ.update(HOME=str(home), FACTORY_HOST="test")
        docs = fixture(home)
        candidate = Path(__file__).resolve().parents[2]
        if cold:
            cold_comparison(home, base.resolve(), candidate, docs)
            return
        old = load(base, "before", docs)
        new = load(candidate, "after", docs)
        baseline = run(old, "waiting")[1]
        first = run(new, "waiting", "--since", "-")[1]
        if not first.startswith(baseline + "Digest: "):
            raise RuntimeError("first report changed")
        reply = run(new, "waiting", "--since", first.split()[-1])[1]
        print(f"Unchanged response   {len(baseline)} -> {len(reply)} bytes  {len(baseline)/len(reply):.1f}x")

        def separate():
            return {**json.loads(run(old, "slot")[1]), **json.loads(run(old, "chat-pending")[1])}

        def combined():
            return json.loads(run(new, "slot", "--with-pending")[1])

        for decode in (False, True):
            print("Local medians, 30 alternating pairs,", "with decoding and validation" if decode else "after decoding")
            if decode:
                a, b = fake_pages(old, docs), fake_pages(new, docs)
                if separate() != combined():
                    raise RuntimeError("slot results differ")
                print(f"slot + chat-pending  {len(a)} -> {len(b)} simulated Linear requests")
            for cmd in ("checks 115 --json", "evidence 115", "list --json", "chat-pending", "waiting"):
                compare(cmd, lambda: run(old, *cmd.split()), lambda: run(new, *cmd.split()))
            compare("slot + chat-pending", separate, combined)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="trusted source tree at 06695f1")
    parser.add_argument("--cold", action="store_true", help="include process startup and source loading")
    options = parser.parse_args()
    main(options.baseline, options.cold)
