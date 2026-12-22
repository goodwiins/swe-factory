"""Run a bounded two-writer Linear storage check on a designated disposable issue."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import re
from threading import Lock
import time
import uuid

FACTORY = Path(__file__).resolve().parents[1] / "payload" / "factory"
PROJECT = json.loads((FACTORY / "repos/swe-factory.json").read_text())["linear"]["project_id"]
TITLE = "[Test] SWE Factory Linear verification"
# Keep these attachments out of every production job URL prefix.
PREFIX = "https://example.invalid/swe-factory-linear-test/"
LOOKUP = """query($u:String!){
  attachmentsForURL(url:$u,first:2){
    nodes{id url metadata issue{id identifier team{id key} project{id}}}
    pageInfo{hasNextPage}
  }
}"""


def load_engine():
    loader = SourceFileLoader("claim_check", str(FACTORY / "bin/factory"))
    engine = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(engine)
    engine.job_urls = lambda: [("swe-factory", PREFIX)]
    return engine


def designated(store, identifier):
    if not re.fullmatch(r"GOO-[1-9][0-9]{0,8}", identifier):
        raise ValueError("Expected a SWE Factory test issue identifier.")
    issue = store.gql("query($i:String!){issue(id:$i){id identifier title team{id key} project{id}}}",
                      {"i": identifier}).get("issue")
    if (not isinstance(issue, dict) or not issue.get("id") or issue.get("identifier") != identifier
            or issue.get("title") != TITLE or (issue.get("team") or {}).get("key") != "GOO"
            or not (issue.get("team") or {}).get("id") or (issue.get("project") or {}).get("id") != PROJECT):
        raise ValueError("Refusing to write outside the designated SWE Factory test issue.")
    return {key: value for key, value in issue.items() if key != "title"}


def read_back(reader, issue, attachment, doc):
    url = PREFIX + doc["id"]
    page = reader.gql(LOOKUP, {"u": url})["attachmentsForURL"]
    expected = {"id": attachment, "url": url, "metadata": doc, "issue": issue}
    if (page["pageInfo"]["hasNextPage"] is not False
            or json.dumps(page["nodes"], sort_keys=True) != json.dumps([expected], sort_keys=True)):
        raise ValueError("Incomplete or mismatched Linear read-back.")


def measure(engine, identifier):
    # Count transport attempts, including any read retries, across the two workers.
    lock = Lock()
    queries = requests = rate_limits = 0

    class MeasuredStore(engine.LinearStore):
        def gql(self, query, variables=None):
            nonlocal queries
            with lock:
                queries += 1
            return super().gql(query, variables)

        def _request(self, req, timeout):
            nonlocal requests, rate_limits
            with lock:
                requests += 1
            try:
                return super()._request(req, timeout)
            except engine.StoreError as exc:
                if str(exc).startswith("Linear HTTP 429:"):
                    with lock:
                        rate_limits += 1
                raise

    start = time.monotonic()
    issue = designated(MeasuredStore(), identifier)

    def prepare():
        job = "test-" + uuid.uuid4().hex
        doc = {"schema": engine.SCHEMA, "id": job, "linear": identifier, "repo": "swe-factory",
               "files": {k: [f"src/{k}/file{i}.py" for i in range(40)] for k in ("predicted", "actual")},
               "notes": ""}
        doc["notes"] = "x" * (engine.PAR_DOC_MAX - len(json.dumps(doc).encode()))
        writer = MeasuredStore()
        writer._issue_ids[identifier] = issue["id"]
        return writer, doc

    def round_trip(worker, over):
        writer, doc = worker
        if over:
            doc["notes"] += "x"
        if (len(json.dumps(doc).encode()) != engine.PAR_DOC_MAX + int(over)
                or engine.par_fit(doc) != over or (over and doc["files"] != {"exclusive": True})):
            raise ValueError("Unexpected claim size or exclusive fallback.")
        writer.write(doc)
        read_back(MeasuredStore(), issue, writer._ids[doc["id"]], doc)
        return len(json.dumps(doc).encode())

    workers = [prepare(), prepare()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        # Do not schedule any updates until both creates have been read back.
        for over in (False, True):
            futures = [pool.submit(round_trip, worker, over) for worker in workers]
            sizes = [future.result() for future in futures]
    elapsed = time.monotonic() - start
    return {"workers": 2, "requests": requests, "read_retries": requests - queries,
            "http_429": rate_limits, "elapsed_seconds": round(elapsed, 3),
            "burst_requests_per_hour": round(requests * 3600 / elapsed),
            "input_bytes": [engine.PAR_DOC_MAX, engine.PAR_DOC_MAX + 1],
            "exclusive_bytes": sizes, "read_back": "confirmed"}


def main(runtime, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-test-issue", required=True, help=f'Issue identifier with exact title "{TITLE}"')
    args = parser.parse_args(argv)
    try:
        print(json.dumps(measure(runtime, args.write_test_issue), indent=2))
    except (runtime.StoreError, ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        # Provider errors can echo submitted metadata. Never print the response or retry a mutation.
        parser.exit(1, f"Check stopped ({type(error).__name__}). Inspect the test issue before retrying.\n")


if __name__ == "__main__":
    main(load_engine())
