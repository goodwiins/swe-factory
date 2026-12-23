"""Run the offline decision replay, prioritize a repair and compare the next pass."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
VERSION = 1
CHANNELS = ("linear", "claude", "codex")
# In order of impact. An accidentally authorized transition always comes
# before a noisy prompt. Only these synthetic test names may enter a report.
CASES = {
    **{f"test_must_wait[{case}-{channel}]": "Keep the job parked. Check the current question and authority."
       for case in ("sensitive", "stale", "defer", "defer-after-missing", "cancel") for channel in CHANNELS},
    **{f"test_saved_answer[{case}-{channel}]": "Check the numbered answer against the reopen record before use."
       for case in ("edited", "substituted", "stale", "missing", "legacy", "link", "original") for channel in CHANNELS},
    **{f"test_mismatched_record[{channel}]": "Compare the saved receipt with the recorded question."
       for channel in CHANNELS},
    **{f"test_conflicting_refresh[{state}]": "Check the decision kind before posting a new question."
       for state in ("changed", "unrecorded")},
    **{f"test_parked_refresh[{state}]": "Preserve the hold, home Mac and terminal gate on a new ask."
       for state in ("resolving", "rewrite", "held", "away", "sensitive")},
    **{f"test_interrupted_upgrade[{state}]": "Re-ask an interrupted legacy approval only at the owner's terminal."
       for state in ("resume", "decline", "changed", "missing", "retry", "handoff")},
    **{f"test_unsettled_approval[{state}]": "Require a settled decision before counting an answer for approval."
       for state in ("deferred", "missing")},
    **{f"test_interrupted_rework[{state}]": "Bind the terminal request to the retained branch before resuming."
       for state in ("ahead", "changed", "moved", "absent", "held", "changes")},
    **{f"test_first_interrupted[{state}]": "Validate the reviewed checkout across a resumed first-push approval."
       for state in ("alias", "wrong", "switch", "advance", "valid",
                     "peer", "peer-auth", "peer-post", "peer-same", "peer-no-marker",
                     "switch-no-marker", "missing-fallback", "missing-recorded", "alias-no-marker", "wrong-no-marker",
                     "legacy-wrong", "legacy-switch", "peer-post-pr", "peer-sync-pr", "peer-standalone", "local-standalone",
                     "current-standalone", "switch-standalone", "retry-standalone",
                     "retained-standalone", "missing-standalone", "dirty-standalone",
                     "dirty-legacy-standalone", "dirty-no-marker",
                     "dirty-resolve", "dirty-auth", "dirty-auth-standalone")},
    **{f"test_resolve_pr_changed_during_auth[{state}]": "Check the PR revision again before saving a waiver."
       for state in ("current", "legacy")},
    "test_interrupted_changed_tip": "Verify the actual checkout before resuming a terminal approval.",
    **{f"test_terminal_checkout_conflict[{state}]": "Check the job checkout before the owner prompt."
       for state in ("sensitive", "resolve", "interrupted",
                     "sensitive-branch", "resolve-branch", "interrupted-branch")},
    **{f"test_resolve_question[{state}]": "Check the question before waiving and explain an interrupted resolution."
       for state in ("changed", "missing", "interrupted", "during", "auth")},
    **{f"test_moved_protected_head[{kind}]": "Keep the protected job parked until fresh authentication."
       for kind in ("SENSITIVE", "resolving", "legacy", "rewrite")},
    **{f"test_moved_interrupted_delivery[{source}]": "Keep uncollected replies on the interrupted resolution's head."
       for source in ("uncollected", "prompt", "ask")},
    **{f"test_moved_approval_evidence[{state}]": "Invalidate the old decision without settling open questions."
       for state in ("legacy", "resolving")},
    **{f"test_moved_head[{phase}-{channel}]": "Recheck the owner's answer after syncing the PR head."
       for phase in ("escalated", "pr-open") for channel in CHANNELS},
    **{f"test_moved_head_post_retry[{outcome}]": "Retry only the new thread, preserving the repair allowance."
       for outcome in ("failed", "uncertain")},
    **{f"test_moved_ordinary_claim[{phase}]": "Keep new optional rework notes available without a question thread."
       for phase in ("pr-open", "blocked")},
    "test_moved_during_rewrite": "Refresh an edited question against the newly observed PR head.",
    **{f"test_moved_first_refusal[{state}]": "Explain an unverifiable PR before the first escalation."
       for state in ("gone", "invalid", "pruned", "legacy-invalid", "empty")},
    "test_moved_explicit_answer": "Retire stale replies and ask after review of the new revision.",
    "test_moved_terminal_review": "Wait for review when sync has advanced beyond the decision revision.",
    **{f"test_moved_recorded_head[{state}]": "Check the decision revision even when the question text matches."
       for state in ("local", "shared", "both", "receipt")},
    **{f"test_legacy_local_rework[{state}]": "Verify older local rework before asking again."
       for state in ("recorded", "legacy", "different")},
    **{f"test_legacy_pruned_branch[{state}]": "Check a retained branch before asking about a removed checkout."
       for state in ("published", "named", "legacy", "unbound", "absent", "legacy-absent",
                     "restored", "nested", "symlink", "moved-nested", "moved-symlink",
                     "vanished", "vanished-legacy", "vanished-local", "alias", "alias-fallback",
                     "fallback-folder", "fallback-branch", "fallback-valid",
                     "recorded-folder", "recorded-branch", "recorded-detached", "recorded-valid",
                     "pr-clone", "pr-linked", "push-retry",
                     "push-retry-local", "push-retry-first", "push-retry-absent", "push-retry-changed",
                     "push-retry-remote", "push-retry-existing", "push-retry-busy", "push-retry-rework",
                     "push-retry-fallback", "push-retry-explicit", "push-retry-foreign", "push-retry-dirty", "push-retry-pr-dirty",
                     "branch-in-use", "branch-released", "stale-registration", "list-failed", "list-partial",
                     "repo-missing", "bisect", "rebase", "gone-rebase", "unrelated-detached")},
    **{f"test_first_push_checkout[{state}]": "Validate the first push checkout before applying a saved retry."
       for state in ("alias", "missing-alias", "plain", "wrong-branch", "foreign", "other-clone", "relocated")},
    **{f"test_checkout_before_reopen[{state}]": "Check the existing checkout before setup can change it."
       for state in ("behind", "behind-pruned", "behind-retry", "behind-pruned-retry",
                     "edited-branch", "null-branch", "git-dir", "bare")},
    **{f"test_legacy_unnamed_rework[{state}]": "Do not apply an old receipt to additional local work."
       for state in ("recorded", "legacy", "changed", "missing")},
    **{f"test_remote_invalid_decision[{state}]": "Check a remote job before crediting its receipt."
       for state in ("invalid", "head", "unanswered", "missing", "pr-open", "unclassified", "legacy-missing")},
    **{f"test_local_rework_head[{state}]": "Only allow verified local rework ahead of a stable PR."
       for state in ("ahead", "diverged", "drift", "fetch", "publish", "late", "unavailable",
                     "unspecified", "published", "headless", "missing", "renewed")},
    **{f"test_moved_active_conflict[{state}]": "Park active work without offering a stale question."
       for state in ("moved", "gone")},
    **{f"test_invalid_shared_decision[{state}]": "Repair malformed shared decision data before asking."
       for state in ("legacy", "empty", "saved", "unclassified", "held", "held-valid")},
    **{f"test_remote_legacy_receipt[{phase}]": "Count the current receipt even when only its kind survived."
       for phase in ("escalated", "pr-open")},
    **{f"test_remote_pr_digest[{state}]": "Use only shared evidence to list another Mac's PR questions."
       for state in ("approved", "legacy", "local-only", "held", "pending")},
    "test_remote_kind": "Never infer the remote question kind from a stale local file.",
    **{f"test_changed_while_flagging[{phase}]": "Refuse an edit made while flagging the issue."
       for phase in ("pr-open", "escalated")},
    **{f"test_moved_before_refresh[{state}]": "Check the published branch before offering a replacement."
       for state in ("escalated", "pr-open", "old-local", "old-decision", "gone", "changed",
                     "shared-old", "shared-new", "first", "build", "review", "local-edit")},
    **{f"test_moved_optional_note[{clock}]": "Keep an obsolete collected note separate from ordinary CI rework."
       for clock in ("normal", "ahead")},
    **{f"test_moved_flat_clock[{state}]": "Keep an old flat comment from crossing a head change under clock skew."
       for state in ("normal", "restore", "github")},
    **{f"test_stale_approval[{state}]": "Keep an unanswered decision open when asking again."
       for state in ("no-hash", "rewrite")},
    **{f"test_earlier_ask[{state}]": "Retain prior settlement only for the original recorded ask."
       for state in ("valid", "deferred", "head", "round")},
    "test_edited_terminal_note": "Authenticate a new written decision from the owner.",
    "test_edited_terminal_rework": "Authenticate rework with the owner's updated decision.",
    **{f"test_reviewed_local_note[{state}]": "Check for known divergence before authenticating reviewed local work."
       for state in ("current", "published", "gone", "diverged", "approve", "new-note")},
    **{f"test_terminal_local_note[{state}]": "Only a new authenticated note covers changed local work."
       for state in ("current", "deferred", "changed", "denied", "unanswered",
                     "removed", "moved", "approval-change", "approval-missing",
                     "approval-stale", "approval-saved", "build-saved", "diverged-saved", "moved-saved",
                     "reverted", "moved-again")},
    **{f"test_protected_local_note[{state}]": "Authenticate only the reviewed protected revision."
       for state in ("current", "changed", "missing", "diverged")},
    "test_blocked_note": "Reject a retired note when retrying a blocked job.",
    **{f"test_waiter_guidance[{state}]": "Give the dependent job the real reason for waiting."
       for state in ("held", "no-hash", "resolving")},
    **{f"test_other_mac_digest[{state}]": "Distinguish missing local evidence from a rewritten question."
       for state in ("pending", "saved", "unrecorded", "deferred", "prior",
                     "old-time", "stale-file", "saved-file", "missing")},
    **{f"test_terminal_question_changed[{step}-{kind}]": "Apply terminal authorization only to the same decision."
       for step in ("auth", "sync") for kind in ("POLICY", "SENSITIVE")},
    "test_protected_flag_repair": "Preserve a protected request and its optional notes during flag repair.",
    **{f"test_legacy_requires_refresh[{channel}]": "Ask once before accepting a reply on an unrecorded question."
       for channel in CHANNELS},
    "test_legacy_edited_discovery": "Route an unrecorded question to the worker before requesting a correction.",
    **{f"test_renewed_handoff[{case}]": "Attach a legacy handoff once and only to the current unedited thread."
       for case in ("retry", "edited", "root-late")},
    **{f"test_legacy_uncollected_clock[{source}]": "An unscoped reply cannot apply to a replacement question."
       for source in ("linear", "github")},
    **{f"test_stale_pr_note[{location}]": "Decline an obsolete decision even when copied into a rework note."
       for location in ("original", "copy", "reasked-copy", "legacy")},
    **{f"test_unavailable_document[{state}]": "Route a missing question to recovery before opening a dialog."
       for state in ("claude", "codex", "undated-pr", "empty", "no-hash")},
    **{f"test_uncollectible_prompt[{prefix}{channel}]": "Check that the collector can accept the answer before asking."
       for prefix in ("", "legacy-") for channel in CHANNELS},
    **{f"test_refresh_location[{state}]": "Only suggest a refresh on an eligible job with a local question."
       for state in ("away", "held", "resolving", "missing")},
    **{f"test_parked_digest[{state}]": "Suppress held jobs and never show a stale local question for a remote job."
       for state in ("held", "held-rewrite", "away-rewrite", "held-away")},
    **{f"test_missing_pr_header[{state}]": "Restore a malformed PR decision before recommending a refresh."
       for state in ("missing-kind", "wrong-verdict", "wrong-kind")},
    "test_missing_reply_recovery": "Show the recovery step for confirmed deletion without repeating the prompt.",
    **{f"test_missing_saved_discovery[{state}]": "Recheck a saved reply once even on a short service read."
       for state in ("earlier", "empty", "tied")},
    **{f"test_tied_correction[{channel}]": "Recheck every reply tied for latest before resuming."
       for channel in CHANNELS},
    **{f"test_tied_receipt_returns[{channel}]": "Wait for the missing local receipt before retrying."
       for channel in ("claude", "codex")},
    **{f"test_mixed_reply_tie[{absent}]": "Match the latest Linear and PR replies together before continuing."
       for absent in ("linear", "github", "legacy")},
    "test_reordered_replies": "Stabilize equal-time replies without crediting a winner.",
    "test_followup_captured": "Collect the completed follow-up without another reminder.",
    **{f"test_late_tie[{channel}]": "Compare the new reply against the last known local receipt."
       for channel in ("claude", "codex")},
    "test_correction_after_older_edit": "Recheck the newer correction before reporting an old edit.",
    **{f"test_capture_blocks_second_prompt[{channel}]": "Check for a completed dialog before asking again."
       for channel in ("claude", "codex")},
    "test_edited_reply": "Keep an edited reply separate from a delayed read.",
    **{f"test_receipt_returns[{channel}]": "Recollect the returned receipt without a second dialog."
       for channel in ("claude", "codex")},
    "test_claude_answers_after_reload": "Verify the answers command refreshes the current Claude session after reload.",
    **{f"test_delivery[{case}-{channel}]": hint for case, hint in (
        ("correction", "Wait for the latest correction without reviving an older answer."),
        ("interrupted", "Verify capture before delivery and retry the collector."),
        ("lost-confirmation", "Retry only confirmation and label cleanup after the transition."),
        ("saved", "Check for repeated prompts or writes after saving."),
    ) for channel in CHANNELS},
    **{f"test_owner_handoff[{case}]": "Return one verified reply link only for the current unanswered question."
       for case in ("claude", "codex", "edited", "other", "wrong-issue", "wrong-site", "moved", "held")},
    "test_stalled_delivery": "Expose delayed delivery without asking for another decision.",
    **{f"test_waiter[{channel}]": "Check the blocker status before asking a dependent job for an answer."
       for channel in CHANNELS},
}
TARGETS = {"extra_prompts": 0, "extra_writes": 0, "confirmations": 1}


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate baseline key")
    return data


def validate(rows, *, baseline=False):
    if not isinstance(rows, dict) or not rows or rows.keys() - CASES.keys():
        raise ValueError("unknown or missing case")
    if not baseline and rows.keys() != CASES.keys():
        raise ValueError("incomplete replay")
    for name, row in rows.items():
        if not isinstance(row, dict) or set(row) != {"passed", "counts"} or type(row["passed"]) is not bool:
            raise ValueError("bad verdict")
        counts = row["counts"]
        if (not isinstance(counts, dict) or counts.keys() - TARGETS.keys()
                or any(type(v) is not int or v < 0 for v in counts.values())):
            raise ValueError("bad measurement")
        targets = TARGETS if name.startswith("test_delivery[") else {}
        if row["passed"] and counts != targets:
            raise ValueError("passing verdict without the expected measurements")
    return rows


def results(path):
    """Never copy stdout, failure text, arbitrary parameters or paths out of the temporary JUnit file."""
    rows = {}
    for test in ET.parse(path).iter("testcase"):
        name = test.get("name")
        if name not in CASES or name in rows or test.find("skipped") is not None or test.find("error") is not None:
            raise ValueError("unexpected, duplicate, skipped or broken case")
        counts = {}
        for item in test.findall("properties/property"):
            key = item.get("name")
            if key in counts or key not in TARGETS:
                raise ValueError("unexpected or duplicate counter")
            counts[key] = int(item.attrib["value"])
        rows[name] = {"passed": test.find("failure") is None, "counts": counts}
    return validate(rows)


def replay():
    with tempfile.TemporaryDirectory(prefix="owner-loop-") as folder:
        path = Path(folder).resolve() / "results.xml"
        cmd = ["./run-tests.sh", "test_owner_loop.py", "--tb=no", "-o", "junit_family=legacy",
               "--junitxml", str(path)]
        status = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, FACTORY_LIVE="0", UV_OFFLINE="1"),
                                stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=180).returncode
        rows = results(path)
    if status != int(any(not row["passed"] for row in rows.values())):
        raise ValueError("runner status disagrees with results")
    return rows


def compare(rows, previous):
    """Every broken case blocks completion, even if more cases improved than regressed."""
    failed = [name for name in CASES if not rows[name]["passed"]]
    fixed = [name for name in previous if not previous[name]["passed"] and rows[name]["passed"]]
    regressed = [name for name in failed if name in previous and previous[name]["passed"]]
    focus = failed[0] if failed else None
    return {"version": VERSION, "total": len(rows), "cases": rows, "failed": failed, "fixed": sorted(fixed),
            "regressed": regressed, "added": sorted(rows.keys() - previous.keys()) if previous else [],
            "next": None if not focus else {"case": focus, "check": CASES[focus],
                "replay": f"FACTORY_LIVE=0 ./run-tests.sh 'test_owner_loop.py::{focus}'"}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="compare against a previous --json report")
    parser.add_argument("--json", action="store_true", help="print only case names, outcomes, counts and guidance")
    args = parser.parse_args(argv)
    try:
        previous = {}
        if args.baseline:
            old = json.loads(args.baseline.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
            if not isinstance(old, dict) or type(old.get("version")) is not int or old["version"] != VERSION:
                raise ValueError("unsupported baseline")
            previous = validate(old["cases"], baseline=True)
            if type(old.get("total")) is not int or old["total"] != len(previous):
                raise ValueError("incomplete baseline")
        report = compare(replay(), previous)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, ET.ParseError):
        print("Incomplete replay. Verify the baseline and run FACTORY_LIVE=0 ./run-tests.sh test_owner_loop.py.",
              file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"{len(CASES) - len(report['failed'])}/{len(CASES)} passed, {len(report['failed'])} failed.")
        if previous:
            print(f"{len(report['fixed'])} fixed, {len(report['regressed'])} regressed, "
                  f"{len(report['added'])} new.")
        for name in report["failed"]:
            print("REGRESSION" if name in report["regressed"] else "FAIL", name)
        if report["next"]:
            print(report["next"]["check"])
            print(report["next"]["replay"])
    return int(bool(report["failed"]))


if __name__ == "__main__":
    sys.exit(main())
