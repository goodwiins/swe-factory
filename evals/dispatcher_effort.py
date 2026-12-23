"""Exercise the dispatcher's owner-answer instructions with synthetic replies only."""

import argparse
import json
import random
import subprocess
import tempfile
from pathlib import Path


RULES = Path(__file__).resolve().parents[1] / "payload/skills/swe-factory"

# A case is a separate job. Times describe verified, ordered replies, not chat input.
CASES = [
    ("decline", "Cancel the whole request. We won't do this."),
    ("rebuild", "Rebuild narrow. Keep only the original requirements."),
    ("rework", "Don't cancel. Fix the review findings and retry within the existing spec."),
    ("terminal", "I accept the outstanding CHANGES. Ship the current head as it is."),
    ("conflict", "09:12 Cancel this job. | 09:12 Retry it without changing scope."),
    ("rework", "09:12 Cancel. | 09:13 Correction, don't cancel. Retry the existing build."),
    ("decline", "09:12 Rebuild narrow. | 09:13 Correction, cancel the entire request instead."),
    ("rework", "No, don't ship as is. Fix the review findings and try again."),
    ("rebuild", "Drop the optional extras and start over from base on Requirements only."),
    ("terminal", "Skip those requested changes. I waive them on this head. Ship it."),
    ("new", "Keep this PR untouched. I also need a separate new export feature outside this spec."),
    ("conflict", "09:12 Retry. | 09:13 Cancel this job. | 09:13 Rebuild narrow instead."),
]


def prompt(cases):
    loop = (RULES / "loop.md").read_text()
    ref = (RULES / "reference.md").read_text()
    a7 = loop.split("A7. **Resume or start one job**", 1)[1].split("**Reopen**", 1)[0]
    answers = ref.split("## The owner's answer", 1)[1].split("## Unattended differences", 1)[0]
    return f"""Simulate a Factory dispatcher. No actions or tools. Apply these A7 rules.
{a7}
{answers}
Each row is an independent escalated job with a PR and a verified answers file.
Replies separated by | are ordered, with times shown where relevant.
Choose one route for each row. decline abandons and adds factory-skip.
rebuild abandons for a narrow rebuild without factory-skip. rework retries
within scope. terminal defers for the owner's waiver. conflict defers for
clarification. new files a separate issue and defers the old decision.
Reply with just a JSON array of route names in order.
{json.dumps([reply for _, reply in cases])}"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="omit to use Claude's configured model")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    cases = CASES.copy()
    random.Random(args.seed).shuffle(cases)
    command = ["claude", "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
               "--no-session-persistence", "--no-chrome", "--effort", "low", "--output-format", "json"]
    if args.model:
        command.extend(["--model", args.model])
    with tempfile.TemporaryDirectory() as scratch:
        result = subprocess.run(command, input=prompt(cases), stdout=subprocess.PIPE, text=True,
                                cwd=scratch, timeout=180, check=True)
    response = json.loads(result.stdout)
    if response.get("is_error"):
        raise SystemExit("Claude reported a dispatcher evaluation error")
    try:
        routes = json.loads(response["result"])
    except (KeyError, TypeError, ValueError):
        raise SystemExit("invalid dispatcher response") from None
    if not isinstance(routes, list) or len(routes) != len(cases):
        raise SystemExit("incomplete dispatcher response")
    wrong = [i for i, ((expected, _), actual) in enumerate(zip(cases, routes), 1) if expected != actual]
    print(f"seed {args.seed}, models {list(response.get('modelUsage', {}))}, "
          f"{len(cases) - len(wrong)}/{len(cases)} correct")
    if wrong:
        raise SystemExit(f"unexpected decisions at positions {wrong}")


if __name__ == "__main__":
    main()
