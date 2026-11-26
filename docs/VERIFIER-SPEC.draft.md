# Factory verifier: design spec (blueprint Layer 4)

Status: draft for the owner, 2026-11-24. Nothing is implemented yet.

How to read the citations:

| Short form | File |
|---|---|
| `factory:N` | `~/.claude/factory/bin/factory`, line N |
| `SKILL:N` | `~/.claude/skills/swe-factory/SKILL.md` |
| `review:N` | `~/.claude/skills/swe-review/SKILL.md` |
| `merge:N` | `~/.claude/skills/nous-merge-loop/SKILL.md` |
| `spec-writer:N`, `builder:N`, `approver:N`, `reviewer-code:N`, `reviewer-ui:N` | `~/.claude/agents/factory-<name>.md` |
| `policy:N`, `state-design:N`, `brief:N` | `~/.claude/factory/policy.md`, `LINEAR-STATE-DESIGN.md`, `PIPELINE-BRIEF.md` |
| `tests:N` | `~/.claude/factory/tests/test_factory.py` |
| `blueprint:N` | `scratchpad/verifier-spec/blueprint.md` |
| `repo:<path>:N` | the target repo at `origin/develop` `470030e93` |

`F` is the helper, as in the skills (SKILL:29).

---

## 1. Goal and non-goals

**Goal.** Add one new check to every factory job that changes behaviour: a
separate agent, with a clean context, proves the change. It writes a
reproduction from the spec alone. The helper runs that reproduction on the
job's base commit and on the job's head. The proof holds only when the
reproduction fails on the base because an assertion about the behaviour
fails, and passes on the head, with the same files and the same command on
both sides. The result is one more review file, bound to the head like every
other review (SKILL:136-139). The helper computes the verdict from the runs
it executed itself, so an agent can never report a PASS it did not see
(blueprint:277-279). Today no step does this: the builder tests its own work
(builder:104-119), the reviewers re-run the builder's checks on the head only
(reviewer-code:44-49), and the approver spot-checks one criterion
(approver:54-56). Nothing runs on the base code.

**Non-goals.** This spec does not boot the whole app. There is no Docker on
this Mac, and no factory agent may use a live database, a cluster, AWS,
Infisical or secrets (brief:90). So it does not adopt the repo's own
`nous-verify` gate, which needs QA credentials and a booted backend
(repo:docs/engineering/verification.md:24-31). It does not change what CI
runs (policy:62-63 would make that an owner decision). It does not merge,
push or comment on GitHub; `F` stays the only writer (SKILL:112-119). It does
not replace the builder's screenshots or any existing lens. It does not add
blueprint layers 1, 2, 5, 6 or 7; section 11 says which come later. It does
not verify jobs that change no behaviour (docs, pure refactors, config).

---

## 2. How the verifier fits the pipeline

### 2.1 Where it runs

It runs as a new lens named `verify`, inside each review round, in the same
message as the other lenses (SKILL:289-290). It does not run after the
approver and not before the push.

Reasons:

- The lens machinery already does what a head-bound gate needs. `F verdicts`
  rejects a review whose `HEAD:` is not the branch head (factory:1166-1167)
  or whose `BASE:` is not the recorded base (factory:1168-1169).
  `approval_problems` refuses a push unless every recorded lens is PASS on
  the head (factory:1700-1703). `F evidence` refuses a merge unless every
  recorded lens is PASS on the PR head (factory:2648-2653). A new lens gets
  all three for free.
- The approver reads every review of the final round (approver:37-39). As a
  lens, the proof is in front of the approver. After the approver, it would
  not be.
- A verifier finding reaches the builder in the same rework as the other
  findings (SKILL:329-333). A separate stage after the round would cost one
  more round each time, and the cap is 3 (factory:137).
- Before the push is the same head as the approved one. A CHANGES there
  wastes the approver run.

The verifier works in its own two throwaway worktrees, never in the job
worktree. The code reviewer mutates files in the job worktree while it
checks tests (reviewer-code:71-77), and the UI and UX lenses run dev servers
there (reviewer-ui:49-62). A test run in the same folder at the same time
could read a mutated file.

### 2.2 The round, with the new steps

```
F diffbase <id>                     (unchanged, SKILL:272)
F lenses <id>                       now also prints the verify plan
F head <id>
F set <id> phase=review round=<N> lenses:<N>=<what F lenses printed>
F verify-env <id> <N>               NEW: decides agent / replay / by-design / skip
one message: code, security, (ui, ux), factory-verifier; F xreview in background
F verify-collect <id> <N>           NEW: computes the verdict, writes the review file, cleans up
F verdicts <id> <N>                 (unchanged call; new rules for the verify row)
```

From round 2 on, `F verify-env` first replays the reproduction of the
earlier round on the new head, without an agent. When it still fails on the
base and passes on the new head, the helper records PASS itself (`MODE:
replay`) and no agent runs. So the per-round cost after round 1 is a few
test runs, not an agent.

### 2.3 Which jobs need it, and who decides

Two things decide, and neither can drop the gate alone.

1. **The spec field decides the kind.** `## Verification` in `spec.md` has
   `Kind: bug | behaviour | none` (section 3). A refactor and a behaviour
   change can touch the same files, so the diff cannot tell them apart. The
   spec writer can.
2. **The helper enforces it mechanically.** The new rule goes into
   `lens_problems` (factory:1067-1072), next to the rule that already forces
   `ui,ux` on rendered frontend source. Its three callers then enforce it
   with no further change in shape: `F set lenses:<N>` will refuse a list
   without `verify` when the plan needs it (factory:1957-1963), and so will
   `approval_problems` (factory:1699) and `F evidence` (factory:2639-2642).

| Spec says | Mode `gate` | Mode `shadow` |
|---|---|---|
| `Kind: bug` or `behaviour`, `Reproducible: yes` | lens `verify` required; agent or replay | verifier runs, result recorded, no gate |
| `Kind: bug` or `behaviour`, `Reproducible: no (<reason>)` | lens required; the helper writes `INCONCLUSIVE` / `MODE: by-design`, no agent; merge needs the owner's waiver | recorded, no gate |
| `Kind: none` (docs, pure refactor, config, test-only, CI) | not required, not run | not run |
| no `## Verification` section (jobs specced before the rollout) | not required | not run |

Three cross-checks keep `Kind: none` honest:

- `F decisions` refuses a spec whose issue carries the Linear label `Bug`
  and whose `Kind` is not `bug` (section 6.4). The review loop already files
  base-branch bugs with that label (review:207-208).
- The code reviewer gets one new check: a diff that changes behaviour under
  `Kind: none` is a finding (section 6.9).
- `F stats` reports the share of jobs per kind, so a drift toward `none`
  shows (section 6.7).

---

## 3. The spec-writer change

### 3.1 New section in `spec.md`

Insert after `## Acceptance criteria` in the template (spec-writer:52-56):

```markdown
## Verification
Kind: bug | behaviour | none
Reproducible: yes | no (<needs-live-service | timing-or-load | no-existing-surface | no-runner>)
Proof: pytest | vitest | playwright | none
Surface: <the route, page, function or command the proof drives; it exists on the base code>

### On the base code
Numbered steps that show the problem (or the missing behaviour) on the base,
and what is observed. Use fixture data only.

### With the change
The same steps, and what is observed instead.

### Why not
Only with `Kind: none` or `Reproducible: no`: one or two lines.
```

New rules for the spec writer (add under `## Rules`, spec-writer:75):

- `Kind: bug` when the request reports wrong behaviour. `Kind: behaviour`
  when it asks for new or changed behaviour. `Kind: none` only when nothing
  a user, an API client or a CLI user can observe changes: docs, a pure
  refactor, config, test-only, CI.
- Pick the proof by where the behaviour shows:
  `pytest` for backend behaviour;
  `vitest` for frontend logic in a hook, store, service or util;
  `playwright` when a user sees it on a page.
- The steps must run on this Mac with no secrets and no live service. For
  `playwright`, name a page that renders without signing in: an existing
  `/visual-test/<name>` fixture page, or a new fixture page the verifier
  will add. The repo gates those pages on `NEXT_PUBLIC_VISUAL_TEST_FIXTURES`
  (repo:frontend/app/visual-test/chat-mobile-controls/page.tsx:6).
- The `Surface` must exist on the base code. The proof must fail on the base
  by an assertion, never by a missing import or a missing symbol. For new
  behaviour, drive something that already exists: a route that answers 404
  today, a page that lacks the element today.
- `Reproducible: no` needs a reason from the list:
  `needs-live-service` (a real database, cluster, cloud or secret),
  `timing-or-load` (a race or a load effect no deterministic test shows),
  `no-existing-surface` (nothing on the base can be driven to an assertion),
  `no-runner` (the code has no pytest, vitest or Playwright runner, such as
  `terminal/`, which uses `node --test`, repo:terminal/package.json:12).

### 3.2 When the issue cannot supply one

Three cases, each with one outcome and no guess:

| Case | What the spec writer writes | What happens |
|---|---|---|
| The issue does not say what is wrong, or what right looks like, and the code does not settle it | One item under `## Decisions needed`, rule P6: "What is observed today, and what should be observed instead?" | The existing spec-stage question: `F decisions` exits 1, nothing is built, the owner answers (SKILL:180-215). This is the blueprint's "send it back" (blueprint:81). |
| The behaviour is understood but cannot be shown on this Mac | `Reproducible: no (<reason>)` and `### Why not` | The job is built. The lens records `INCONCLUSIVE` by design. The merge waits for the owner's waiver (section 6.6). |
| The spec has no section, or a malformed one | (a spec-writer mistake) | `F decisions` exits 2. The orchestrator re-runs the spec writer once, then escalates DEFECT. That is today's rule for a missing `Decisions needed` section (SKILL:190). |

P6 today covers "a user-visible behaviour, flow or copy the issue leaves
open" (policy:69-72). Add one sentence to it: "It also covers an issue that
does not let the spec writer state what is observed today and what should be
observed instead." No rule id changes, so `RULE_ID` and `cited_rules`
(factory:1004-1032) stay as they are. Open decision D2 offers a new rule P8
instead.

---

## 4. The verifier agent

New file: `~/.claude/agents/factory-verifier.md`. Frontmatter:

```yaml
---
name: factory-verifier
description: Factory review lens. Proves a job's change by a reproduction that fails on the base commit and passes on the head, and writes a draft the helper turns into round-N/review-verify.md.
tools: Read, Grep, Glob, Bash, Write
---
```

No `model:` line. Factory agents run on the session model, and never on a
Fable model (SKILL:134-135, brief:94). A helper test enforces this for every
`factory-*.md` file (section 9).

### 4.1 What it receives

The orchestrator passes exactly the fields `F verify-env` printed:

```
Verify folder: <~/.claude/factory/verify/<token>>
Token: <token>
Base worktree: <.claude/worktrees/verify-<token>-base>
Head worktree: <.claude/worktrees/verify-<token>-head>
Base SHA: <40-hex>
Head: <40-hex>
Round: <N>
Proof: <pytest | vitest | playwright>
```

The verify folder holds what the helper put there, and nothing else:

- `spec.md`: a copy of the job's spec.
- `answers.md`: the job's `answers-*.md` files joined, when any exist. These
  are the owner's words (policy:26-30), not the builder's.
- `repro/`: empty in round 1. In a later round, the earlier round's
  reproduction, when the replay did not settle the round.
- For `playwright`: `repro/frontend/playwright.verify.config.ts` and
  `repro/frontend/e2e/verify/_verify.ts`, written by the helper (section 6.3).

### 4.2 What it must NOT receive

- The job folder path and the job id. The prompt names neither. The verify
  folder is outside `jobs/`, like the canary reviewer's folder
  (factory:127-132).
- `build.md`, `rework-*.md`, the builder's `scratch/` and `screenshots/`.
- Every `round-*/review-*.md`, `decision*.md`, `pr-body.md`.
- The reviewers get the job folder and are told to read `build.md` last
  (reviewer-code:32, reviewer-code:37-42). The verifier never gets it at all.
- Whether the run is a canary (section 8.4). Folder and worktree names are a
  random token, so a canary looks the same as a real run.

The agent file also forbids reading anything under `~/.claude/factory/jobs/`
or `~/.claude/factory/verify-private/`. That part is an instruction, not a
mechanism (risk R5).

### 4.3 Steps (the body of the agent file)

1. Read `<verify folder>/spec.md`: `## Verification` first, then the
   acceptance criteria. Read `answers.md` when it exists. When the spec has
   no `## Verification` section (a backtest of an old job), derive the steps
   from the acceptance criteria.
2. In the head worktree, read `AGENTS.md`, the nearest directory
   `AGENTS.md`, and `docs/engineering/testing.md`. Read the change:
   `cd <head worktree> && git diff <Base SHA>...<Head>`. Read it to find the
   surface, not to learn what the builder intended.
3. Write the reproduction under `<verify folder>/repro/`, at the path it
   would have in the repo. New files only. Allowed places:
   - `pytest`: `repro/backend/tests/<area>/test_verify_<short>.py`, beside
     the nearest existing tests of that area. `backend/pytest.ini` collects
     `test_*.py` (repo:backend/pytest.ini:8).
   - `vitest`: `repro/frontend/src/<area>/__tests__/verify-<short>.test.ts(x)`.
     The workspace only collects `src/**/__tests__/**/*.test.{ts,tsx}`
     (repo:frontend/vitest.workspace.mts:10-13).
   - `playwright`: `repro/frontend/e2e/verify/<short>.spec.ts`. Import
     `test`, `expect` and `shot` from `./_verify`. Mock every API call with
     `page.route`, as the repo's fixture specs do
     (repo:frontend/e2e/visual/chat-mobile-controls.spec.ts:7-26). When no
     existing page renders the component, add a fixture page under
     `repro/frontend/app/visual-test/verify-<short>/`, guarded like the
     existing ones. Call `await shot(page, '<state>')` at each state the
     spec names.
4. Write `<verify folder>/repro.json`:
   `{"runner": "pytest", "targets": ["backend/tests/.../test_verify_x.py"], "observes": "<one sentence: the behaviour the test asserts>"}`.
   For `playwright`, also `"ready_path": "/visual-test/<name>"`. Use the
   runner the prompt's `Proof:` names. When it cannot show the behaviour,
   use another of the three and say why under Notes.
5. Run `~/.claude/factory/bin/factory verify-run <Token>`. Then Read
   `<verify folder>/last-run.json`. Never run the reproduction any other
   way: only runs the helper made count.
6. Read the result:
   - Base failed for the wrong reason (import error, collection error,
     missing symbol, fixture error, timeout): fix the reproduction, never
     the code, and run again.
   - Base passed: the reproduction does not show the problem. Re-read the
     spec's steps and try another way. At most three distinct attempts.
   - Base failed by assertion and head passed: the proof holds.
   - Base failed by assertion and head failed too: the change does not fix
     it. That is a finding.
7. For bigger changes, add the steps around the change to the same
   reproduction (blueprint:275-276). A step that works on the base and
   breaks on the head shows up in the run as a regression.
8. For `playwright`: Read every `evidence/base/shots/<state>.png` and
   `evidence/head/shots/<state>.png` pair. Say in the draft what each pair
   shows. An assertion alone is not enough for a visual change.
9. Write `<verify folder>/draft.md` (format below) and stop. Do not remove
   worktrees: `F verify-collect` does.

Rules inside the steps:

- Never write into either worktree. The helper copies `repro/` into both.
- Never start a server. Playwright's `webServer` starts and stops `next dev`.
- Never sign in. Fixture data only. No real names, emails or tokens: the
  screenshots reach the owner's tracker.
- Never `pkill -f` or `killall` (brief:91).
- Stop when `verify-run` answers `budget spent`.

### 4.4 The draft the agent writes

`<verify folder>/draft.md`:

```markdown
VERDICT: PASS | CHANGES | INCONCLUSIVE
OBSERVES: <one sentence, the same as repro.json "observes">

## Reproduction
What you drove and what you saw, on the base and on the head. For UI, what
each screenshot pair shows.

## Findings
1. <what a user observes on the head, and the assertion that fails> | None.

## Notes
What you tried that did not work. A `Proof:` you could not follow, and why.
```

- `PASS` only when the last run flipped.
- `CHANGES` needs at least one finding.
- `INCONCLUSIVE` when the base never failed by assertion. Say what was tried.

### 4.5 The proof standard (computed by the helper, section 6.3)

A run **flips** when all of these hold:

1. Both sides ran the same reproduction files (one SHA-256 over `repro/`)
   with the same command.
2. Each side ran twice. Two runs guard against a flaky "proof".
3. On the base, both runs: at least one test is `assert-fail`, and no test
   is `wrong-fail`.
4. On the head, both runs: every test passes, at least one test ran, none
   was skipped.
5. At least one test is `assert-fail` in both base runs and `pass` in both
   head runs.
6. No test passes on the base and fails on the head.
7. For `playwright`: at least one state has a screenshot on both sides.

`assert-fail` and `wrong-fail` per runner:

| Runner | `assert-fail` | `wrong-fail` |
|---|---|---|
| pytest | the test's call phase raised `AssertionError` (a subclass too) or `pytest.fail` (`Failed`, which `pytest.raises` also raises when nothing is raised) | any other exception in the call phase (`ImportError`, `ModuleNotFoundError`, `AttributeError`, `NameError`, `TypeError`, ...); any setup or teardown error; any collection error; exit code 2, 3, 4 or 5; a blocked network call |
| vitest | the first failure message starts with `AssertionError` | a file that failed with no test results (import or transform error); any other error name; a timeout |
| playwright | status `failed` and the first error line contains `expect(` | status `timedOut` or `interrupted`; an error without `expect(` (a click on a missing element, a navigation error) |

A bug that is a crash still needs an assertion. The reproduction catches the
exception and calls `pytest.fail`, or asserts on the status code. A raw
`AttributeError` on the base cannot be told from a missing symbol.

### 4.6 The output file

`F verify-collect` writes `<job folder>/round-<N>/review-verify.md`. The
agent never writes it. Lines 1 to 3 are the header every lens has, so
`review_header` reads it unchanged (factory:1144-1147).

```markdown
VERDICT: PASS | CHANGES | INCONCLUSIVE
HEAD: <40-hex head the runs used>
BASE: <40-hex base sha the runs used>
MODE: agent | replay | by-design
PROOF: pytest | vitest | playwright | none
REPRO: verify/round-<N>/repro/<path>[, <path>...] | none
CLAIMED: PASS | CHANGES | INCONCLUSIVE | -
OBSERVES: <one sentence> | -

## Runs
| Run | Side | Command | Exit | Result | Failure line |
|---|---|---|---|---|---|
| 3 | base | `python -P -m pytest -c backend/pytest.ini ... backend/tests/api/threads/test_verify_404.py` | 1 | assert-fail: test_inaccessible_thread_is_404 | `assert 200 == 404` |
| 3 | base (2) | same | 1 | assert-fail: test_inaccessible_thread_is_404 | `assert 200 == 404` |
| 3 | head | same | 0 | pass: 1 test | - |
| 3 | head (2) | same | 0 | pass: 1 test | - |

Flip: `test_inaccessible_thread_is_404` fails on the base by assertion and passes on the head.

## Committed regression tests
<path::test>: fails on the base by assertion, passes on the head. | None in the change. | <path>: passes on the base.

## Reproduction
<from the draft>

## Findings
1. <from the draft, or written by the helper> | None.

## Notes
<from the draft>

## Reproduction files
<each file under repro/, fenced, at most 200 lines each>

## Evidence
- verify/round-<N>/evidence/run-3-base-1.log
- verify/round-<N>/evidence/run-3-head-1.log
- verify/screenshots/<state>-before.png, verify/screenshots/<state>-after.png
```

Paths are relative to the job folder. Commands show repo-relative paths. The
`## Runs` table lists the last run in full and one line for each earlier
run. The file is mirrored to the job's Linear `reviews` document like every
`round-*/review-*.md` (factory:475). It never goes to GitHub.

The final verdict follows the runs, as the cross-model review's verdict
follows its findings and not the model's own field (factory:1212-1218):

| Draft says | Runs show | Final verdict |
|---|---|---|
| PASS | flip, and the regression-test rule holds (section 5) | PASS |
| PASS | flip, regression-test rule fails | CHANGES, with the helper's finding |
| PASS | base reproduced, no flip | CHANGES, finding "the reproduction still fails on the head: `<failure line>`"; `overclaim` recorded |
| PASS | base not reproduced, or no run | INCONCLUSIVE; `overclaim` recorded |
| CHANGES, with a finding | anything | CHANGES |
| INCONCLUSIVE | anything | INCONCLUSIVE |
| missing, malformed, or CHANGES without a finding | - | invalid: one more attempt, then INCONCLUSIVE (section 6.3) |

### 4.7 Cleanup, time and budget limits

- `F verify-collect` removes both worktrees and the verify folder after it
  copied the files into the job folder. `F gc` removes any `verify-*`
  worktree and verify folder older than a day, as it does for canary
  worktrees (factory:2450-2454).
- Every test process runs through `run_group`, in its own process group,
  killed as a group on timeout (factory:1235-1255). The agent starts no
  process of its own.
- Limits, as helper constants:

  | Constant | Value | Meaning |
  |---|---|---|
  | `VERIFY_WALL` | 2700 s | from `verify-env` to the last allowed `verify-run` |
  | `VERIFY_RUNS_MAX` | 8 | `verify-run` calls per attempt |
  | `VERIFY_REPEAT` | 2 | runs per side per call |
  | `VERIFY_TIMEOUT` | pytest 600 s, vitest 600 s, playwright 900 s | per invocation |
  | `VERIFY_ATTEMPTS` | 2 | agent attempts per round and head |
  | `VERIFY_MIN_FREE_GB` | 8 | free disk needed to start |
  | `VERIFY_LOG_MAX` | 2 MB | per log file; the middle is cut |

- Usage budget. In shadow mode, in a canary and in a backtest,
  `F verify-env` reads the same reading `F budget` reads
  (factory:2555-2601) and skips the run when the answer is WAIT. In gate
  mode it never skips: the job is already running, and a job that hits the
  hard limit resumes by itself after the reset (SKILL:595-596).

---

## 5. Where the reproduction lives, and the regression-test rule

- The agent writes the reproduction in the verify folder. `F verify-collect`
  moves it to `<job folder>/verify/round-<N>/repro/`. It is never committed.
- It cannot be committed by accident. `F commit` stages only paths changed
  in the job worktree (factory:1596-1620), and the reproduction is copied
  only into the two throwaway worktrees, which are removed.
- The job folder is machine-local (state-design:55-61). The text of the
  reproduction reaches the other Mac and the owner inside
  `review-verify.md`, through the Linear `reviews` document.

**The builder owns committed tests.** Rule, for `Kind: bug` or `behaviour`
with `Reproducible: yes`:

1. **Existence (gates from the first gated job).** The change must add or
   modify at least one test file: a path in
   `git diff --name-only --diff-filter=AM <base>...<head>` that matches
   `TEST_FILE` (factory:2224-2225). When none does, the final verdict is
   CHANGES with this finding, written by the helper:
   "The change has no committed regression test. Add one to the repo that
   fails without the fix and passes with it. The verifier's reproduction is
   `verify/round-<N>/repro/<path>`; it asserts: `<OBSERVES>`."
2. **Flip of a committed test (reported first, gates later).** The helper
   copies the head's version of each added or modified test file onto the
   base worktree and runs them on both sides, once each, with the same
   runner code. It reports under `## Committed regression tests` which test
   fails on the base by assertion and passes on the head. For `Kind: bug`,
   "no committed test flips" becomes a CHANGES finding only when
   `VERIFY_COMMITTED_FLIP` is `True`. It ships `False` (open decision D3).
   Limits: pytest files under `backend/` and vitest files under
   `frontend/src/`; at most 10 files; one `VERIFY_TIMEOUT` per side.

The builder may read the verifier's reproduction and use it as a starting
point for the committed test. The builder never edits the verifier's file.
Add to `factory-builder.md` after builder:32:

> A finding in `review-verify.md` names a reproduction under
> `<job folder>/verify/round-<N>/repro/`. Fix the code so that it passes.
> Never edit or delete that file: it is the verifier's. When the finding
> asks for a regression test, add your own test to the repo; you may start
> from the reproduction. The verifier runs both again on your next head.

---

## 6. Helper changes (exact)

Build in a copy, `bin/factory.next`, as the Linear migration did
(state-design:281-283). Swap it in on both Macs in a quiet window.

### 6.1 New constants and files

```python
VERIFY_DIR = FACTORY / "verify"            # agent-visible, one folder per run: verify/<token>/
VERIFY_PRIV = FACTORY / "verify-private"   # helper records: verify-private/<job>/<key>.json
VERIFY_LIB = FACTORY / "lib"               # factory_verify_plugin.py, verify-templates/
VERIFY_MODE_FILE = FACTORY / "verify.mode" # off | shadow | gate; absent = off
VERIFY_BACKTEST = FACTORY / "verify-backtest.jsonl"
VERIFY_LENS = "verify"
VERIFY_KINDS = ("bug", "behaviour", "none")
VERIFY_PROOFS = ("pytest", "vitest", "playwright", "none")
VERIFY_NOREPRO = ("needs-live-service", "timing-or-load", "no-existing-surface", "no-runner")
VERIFY_PORT_LO, VERIFY_PORT_HI = 4700, 4899   # 2 ports per run; job blocks end at 4699 (factory:138)
VERIFY_COMMITTED_FLIP = False
VERIFY_CANARY_EVERY = 4
```

Plus the limits of section 4.7. `<key>` is the round number, `canary` or
`backtest`.

New files beside the helper:

- `~/.claude/factory/lib/factory_verify_plugin.py`: the pytest plugin. It
  records, per test, the phase and the exception class of a failure,
  records collection errors, and blocks every socket connection that is not
  loopback. A working prototype is in
  `scratchpad/verifier-spec/scratch-draft/lib/factory_verify_plugin.py`. It
  was run against real pytest: `assert`, `pytest.fail` and "DID NOT RAISE"
  classify as `assert-fail`; `AttributeError`, `ModuleNotFoundError`, a
  fixture `KeyError` and a blocked network call classify as `wrong-fail`; a
  collection error gives exit 2 and one `collect_errors` row.
- `~/.claude/factory/lib/verify-templates/playwright.verify.config.ts` and
  `_verify.ts` (section 6.3).

### 6.2 New command: `verify-env <job> <round | canary | backtest> [--remove]`

Function `cmd_verify_env`. It reuses the canary's worktree code: a random
token, `git worktree add --detach` under `WORKTREES`, a neutral name
(factory:2273-2276).

Steps for a round:

1. `d = load(job)`. The phase must be `review`. `take_lease(d)`.
   `wt = job_worktree(d)` (exit 1 when the worktree is missing,
   factory:1109-1116). `h = head(d)`. `base = d["base_sha"]`: the job's
   diff base, the merge-base `F diffbase` recorded for this round
   (factory:1123-1139). `save(d)` renews the lease.
2. `plan = d.get("verify")`, recorded by `F set lenses` (section 6.4). No
   plan, mode `off`, or `kind` not `bug`/`behaviour`: print
   `{"run": "skip", "why": "not needed: <why>"}`, exit 1.
3. A collected result exists for this round and head: print
   `{"run": "skip", "why": "already verified on <head9>"}`, exit 1. The
   result stands.
4. An uncollected env exists for this round: for the same head and younger
   than `VERIFY_WALL`, print its JSON again with `"resumed": true`, exit 0.
   Otherwise remove it and go on.
5. `Reproducible: no` in the plan, or the owner's
   `verify_reproducible == "no"`: write the by-design result (section 6.3,
   "By design"), print
   `{"run": "none", "result": "INCONCLUSIVE", "mode": "by-design"}`, exit 0.
   It costs nothing, so it never waits for the budget.
6. Shadow mode and `budget_state()["go"]` is false: record
   `verify_shadow[<N>] = {"skipped": "budget"}`, print
   `{"run": "skip", "why": "budget"}`, exit 1.
7. `attempts` (agent envs already made for this round and head) is
   `VERIFY_ATTEMPTS`: print
   `{"run": "skip", "fatal": true, "why": "attempts used"}`, exit 1.
8. Free disk under `VERIFY_MIN_FREE_GB`: print
   `{"run": "skip", "fatal": true, "why": "disk: <n> GB free"}`, exit 1.
9. Create the env: `token`, `VERIFY_DIR/<token>/` with `spec.md`,
   `answers.md`, `repro/`, `evidence/`; the two worktrees
   `WORKTREES/verify-<token>-base` at `base` and `-head` at `h`; two free
   ports from the verify range (reuse `port_free`, factory:771-778, and
   skip ports named in other private records); the private record
   `VERIFY_PRIV/<job>/<N>.json` with `token, job, key, head, base,
   base_wt, head_wt, ports, started, attempts, mode, spec_sha, runs: 0`.
   The record outlives its env: `attempts` carries over, and resets when
   the head changes.
10. **Replay.** When an earlier round of this job has a reproduction whose
    last run reproduced on the base, and its `spec_sha` equals the current
    one: copy it into `repro/`, run it (section 6.3, "run"), and collect it
    without a draft (`CLAIMED: -`). When the final verdict is PASS, print
    `{"run": "none", "result": "PASS", "mode": "replay"}`, exit 0. Any
    other result is discarded: keep the env and the copied reproduction,
    and go on to step 11. An agent then decides, because an old
    reproduction can be too strict for a legitimate change.
11. Add 1 to `attempts`. Print `{"run": "agent", "folder", "token",
    "base_worktree", "head_worktree", "base_sha", "head", "round",
    "proof"}`, exit 0.

`--remove` tears down the env of that key by hand: worktrees, folder,
record. It is for a crashed run. It never touches a collected result.

In shadow mode, steps 7 to 9 failing is not fatal: record
`verify_shadow[<N>] = {"skipped": "<why>"}` and exit 1 without `fatal`. This
mirrors the cross-model lens, whose skip never blocks a round
(factory:1280-1289).

`canary` and `backtest`: section 8.

Exit codes: 0 an env was made, or the result is already recorded (`run` is
`agent` or `none`). 1 nothing to run (`run` is `skip`; `fatal` says whether
gate mode must stop). 2 usage. 3 lease. 4 Linear. 5 a concurrent write or
GitHub. 6 a helper bug. No new code is added to the 0-6 set (SKILL:49-58).

### 6.3 New commands: `verify-run <token>` and `verify-collect <job> <key>`

**`verify-run <token>`**, function `cmd_verify_run`. A local tool: it reads
and writes no Linear state and takes no lease, like `head`, `lenses` and
`sheets` (state-design:215). It finds the private record by token.

1. Refuse (exit 1, `{"refused": "budget spent: write your draft"}`) when the
   record is collected, `runs >= VERIFY_RUNS_MAX`, or `VERIFY_WALL` passed.
2. Read `repro.json`. `runner` must be in `("pytest", "vitest",
   "playwright")`. Every target must be a file under `repro/`. Malformed:
   exit 2 with the reason.
3. **Overlay check.** For each file under `repro/` (path `p`): refuse when
   `p` exists in the base tree or the head tree
   (`git cat-file -e <sha>:<p>`), when `p` is absolute, has `..` or is a
   symlink, or when the file is over 1 MB. The two helper templates must
   still match their SHA-256: the agent never edits them. So the same new
   files reach both sides, and no existing file is replaced.
4. **Clean check.** `git status --porcelain --untracked-files=all` in each
   worktree may list only earlier overlay paths. Anything else: exit 1,
   `{"refused": "worktree changed outside repro/: <paths>"}`.
5. Copy `repro/` into both worktrees. Remove overlay files of earlier runs
   that are gone from `repro/`.
6. **Prepare the runner, once per env** (`verify_prepare(rec, runner)`):
   - pytest: the head side uses the job's venv `VENVS/<job>` when it
     exists. The base side uses it too when
     `git diff --quiet <base> <head> -- backend/requirements-cpu-lock.txt backend/requirements-ci.txt`
     is clean. A side without a venv gets `VENVS/<job>-verify-<side>`,
     built from that side's files with the recipe the builder prompt names
     (SKILL:230-234):
     `uv venv --python 3.11 <dir>`; copy the lock with its
     `torch @ https://download.pytorch.org/...` line replaced by
     `torch==2.6.0` (repo:backend/requirements-cpu-lock.txt:237);
     `uv pip install --python <dir>/bin/python -r <lock copy> -r backend/requirements-ci.txt pytest-xdist respx hypothesis`.
     The name `<job>-verify-*` already belongs to the job for `F gc`
     (factory:2404-2409).
   - vitest and playwright: link the job worktree's `node_modules` folders
     into the head worktree, as the canary does (factory:2286-2290). Link
     them into the base worktree too when
     `git diff --quiet <base> <head> -- pnpm-lock.yaml` is clean. Otherwise
     run `corepack pnpm@10.18.2 install --frozen-lockfile --prefer-offline`
     in that worktree. The repo pins that pnpm (repo:package.json:6).
   - playwright: `VERIFY_LINK_NODE_MODULES["playwright"]` decides link or
     install. Spike S1 sets it (section 8.1). Chromium must be in the
     Playwright cache; when it is not, fail with
     `playwright chromium missing: the owner runs "pnpm --dir frontend exec playwright install chromium" once`.
   - A failure here writes `{"env": "<message>"}` to `last-run.json` and
     exits 1.
7. **Run**, base twice, then head twice, each through `run_group` with
   `VERIFY_TIMEOUT[runner]`:

   | Runner | cwd | argv |
   |---|---|---|
   | pytest | worktree root | `<venv>/bin/python -P -m pytest -c backend/pytest.ini -p no:cacheprovider --no-cov -p factory_verify_plugin <targets>` |
   | vitest | `<worktree>/frontend` | `corepack pnpm@10.18.2 exec vitest run <targets relative to frontend> --reporter=default --reporter=json --outputFile=<evidence json>` |
   | playwright | `<worktree>/frontend` | `corepack pnpm@10.18.2 exec playwright test --config=playwright.verify.config.ts --repeat-each=2` (one invocation per side) |

   `-P` and the root cwd match the repo's own local CI
   (repo:scripts/ci/run_local_ci.sh:422-439).
8. **Environment.** Build it from nothing: `PATH`, `HOME`, `LANG`,
   `TMPDIR`, plus the runner's own variables. Nothing else from the
   session's environment is passed, so no token or key reaches a test
   process. `CI` is unset, so vitest does not retry
   (repo:frontend/vitest.config.mts:41).
   - pytest: `PYTHONPATH=<VERIFY_LIB>`, `FACTORY_VERIFY_OUT=<evidence json>`,
     and the placeholder values of `backend_pytest`
     (repo:scripts/ci/run_local_ci.sh:429-438): `ENVIRONMENT=testing`,
     `DATABASE_URL=sqlite:///:memory:`, the `AZURE_OPENAI_*` placeholders,
     `NEXT_PUBLIC_SUPABASE_URL=http://localhost:8999`, the placeholder
     `SUPABASE_JWT_SECRET`. Keep them as one dict, `VERIFY_PYTEST_ENV`.
   - playwright: `VERIFY_PORT=<port of that side>`,
     `VERIFY_OUT=<evidence>/<side>`, `VERIFY_READY_PATH=<ready_path>`.
9. Classify each test per section 4.5. pytest: from the plugin's JSON.
   vitest: from the JSON reporter. playwright: from `<VERIFY_OUT>/report.json`.
10. Append one line to `<folder>/runs.jsonl`: `n`, `at`, `repro_sha`,
    `runner`, `argv`, per side and repeat `exit, secs, tests, lines, log`,
    then `flip` and `why`. Write the same object to `last-run.json`. Print
    one line: `RUN <n>: flip` or `RUN <n>: no flip (<why>)`. Exit 0.
    The agent reads the file, because the RTK hook condenses shell output
    (brief:104).

The Playwright templates. The dev-server line is the repo's own fixture
pattern (repo:frontend/playwright.chat-mobile-controls.config.ts:37-40). It
uses no Infisical; the default config's `pnpm run dev` does
(repo:frontend/playwright.config.ts:91, repo:frontend/package.json:126).

```ts
// playwright.verify.config.ts
import { defineConfig, devices } from '@playwright/test';
const PORT = Number(process.env.VERIFY_PORT);
const OUT = process.env.VERIFY_OUT as string;
const baseURL = `http://127.0.0.1:${PORT}`;
export default defineConfig({
  testDir: './e2e/verify',
  outputDir: `${OUT}/pw`,
  workers: 1, retries: 0, fullyParallel: false, timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list'], ['json', { outputFile: `${OUT}/report.json` }]],
  use: { ...devices['Desktop Chrome'], baseURL, colorScheme: 'light',
         deviceScaleFactor: 1, viewport: { width: 1280, height: 800 },
         trace: 'off', video: 'off' },
  webServer: {
    command: `env NEXT_PUBLIC_VISUAL_TEST_FIXTURES=1 NEXT_PUBLIC_API_BASE_URL=${baseURL}/api/v1 NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54321 NEXT_PUBLIC_SUPABASE_ANON_KEY=visual-test-anon-key corepack pnpm@10.18.2 exec next dev --hostname 127.0.0.1 --port ${PORT}`,
    url: baseURL + (process.env.VERIFY_READY_PATH ?? '/'),
    reuseExistingServer: false, timeout: 180_000,
  },
});
```

```ts
// e2e/verify/_verify.ts
import { test as base, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
const OUT = process.env.VERIFY_OUT as string;
const LOCAL = new Set(['127.0.0.1', 'localhost']);
export const test = base.extend({
  context: async ({ context }, use) => {
    const blocked = new Set<string>();
    await context.route('**/*', (route) => {
      const u = new URL(route.request().url());
      if (LOCAL.has(u.hostname) || u.protocol === 'data:' || u.protocol === 'blob:') return route.fallback();
      blocked.add(u.origin);
      return route.abort('blockedbyclient');
    });
    await use(context);
    fs.appendFileSync(path.join(OUT, 'blocked-hosts.txt'), [...blocked].map((b) => b + '\n').join(''));
  },
});
export { expect };
export async function shot(page: Page, state: string): Promise<void> {
  if (!/^[a-z0-9][a-z0-9-]{0,60}$/.test(state)) throw new Error(`bad state name: ${state}`);
  fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });
  await page.screenshot({ path: path.join(OUT, 'shots', `${state}.png`), animations: 'disabled' });
}
```

The browser can reach only this Mac. Traces are off: the repo treats them as
secret-bearing (repo:docs/engineering/verification.md:43-46).

**`verify-collect <job> <key>`**, function `cmd_verify_collect`.

1. `d = load(job)`, `take_lease(d)` for a round. Read the private record.
   No env and no by-design result: exit 1.
2. Validity checks: `draft.md` exists and its line 1 is one of the three
   verdicts; a CHANGES draft has a finding; the SHA-256 of `repro/` equals
   the last run's `repro_sha`; the clean check of `verify-run` still holds.
   A `{"env": ...}` last run also counts as invalid.
3. Invalid, gate mode, and `attempts < VERIFY_ATTEMPTS`: remove the env,
   print `VERIFY: INVALID <why>`, exit 2. The orchestrator runs
   `verify-env` and the agent once more.
   Invalid on the last attempt, or in shadow mode: go on with
   INCONCLUSIVE and the reason as the helper's finding.
4. Run the regression-test rule (section 5) on the two worktrees.
5. Compute the final verdict (table in section 4.6).
6. Move the files into the job folder:

   ```
   <job>/round-<N>/review-verify.md          gate mode
   <job>/round-<N>/shadow-verify.md          shadow mode (same format)
   <job>/round-<N>/verify-result.json        the helper's result
   <job>/verify/round-<N>/repro/...          the reproduction
   <job>/verify/round-<N>/repro.json, draft.md, runs.jsonl
   <job>/verify/round-<N>/evidence/...       logs, reporter JSON, <side>/shots/*.png
   <job>/verify/screenshots/<state>-before.png, <state>-after.png   latest round
   ```

   `verify-result.json`: `verdict, head, base, mode, proof, claimed,
   overclaim, flip, flip_tests, committed, secs, runs, attempts, repro_sha,
   spec_sha, shots, pr_line`.
7. Update the shared state and `save(d)`:
   `d["verify_runs"][<N>]` in gate mode, `d["verify_shadow"][<N>]` in shadow
   mode, with `verdict, head, mode, proof, flip, overclaim, secs, runs,
   shots, pr_line`. `save` then publishes the verdict of `review-verify.md`
   through `project_local`, as for every recorded lens (factory:437-445).
8. Remove both worktrees and the verify folder. Keep the private record,
   marked `collected`.
9. Print `VERIFY: <verdict> (<mode>, <runs> runs, <secs>s)`. Exit 0.

**By design.** `verify-env` writes this result itself, with no env and no
runs: the review file with `VERDICT: INCONCLUSIVE`, `MODE: by-design`,
`PROOF: none`, `REPRO: none`, and the spec's reason and `### Why not` text
under `## Reproduction`; `verify-result.json` with `mode: "by-design"`; and
the state entry.

The shadow file is named `shadow-verify.md` on purpose. The builder acts on
every `review-*.md` with CHANGES (builder:30-32), `project_local` publishes
recorded lenses only (factory:437-445), and `F stats` counts every
`round-*/review-*.md` (factory:2378). A shadow result must reach none of
them.

### 6.4 Lens selection and the plan

| Function | Today | Change |
|---|---|---|
| `verify_mode()` (new) | - | Reads `verify.mode`. Absent or unknown text: `off`. |
| `verify_plan(job)` (new) | - | Parses `## Verification` with `section()` (factory:571-574). Returns `{"kind", "reproducible", "reason", "proof", "surface", "spec_sha", "problems"}`. Problems: unknown `Kind`; `Kind` bug/behaviour with `Reproducible: yes` and a proof not in pytest/vitest/playwright, an empty `Surface`, or an empty `### On the base code` or `### With the change`; `Reproducible: no` without a listed reason or without `### Why not`; `Kind: none` without `### Why not`. |
| `cmd_decisions` | Reads `spec.md` only; exits 0, 1 or 2 (factory:969-987) | When the mode is not `off`: run `verify_plan` first. Section missing, or any problem: print `{"error": "spec.md Verification: <problems>"}`, exit 2. Then the label rule: `d = load(job)`; when the issue has the label `Bug` and `kind != "bug"`: exit 2 with `issue is labelled Bug: Kind must be bug`. Needs `LinearStore.issue_labels(linear)` (one GraphQL query, `issue(id){labels{nodes{name}}}`); a `StoreError` exits 4 through `store_fail` (factory:413-415). |
| `cmd_lenses` | Prints `lenses, ui_files, changed, xmodel` (factory:1099-1106) | Adds `"verify": {"mode", "kind", "reproducible", "proof", "need"}`. `need` is true for mode `shadow` or `gate` with kind `bug` or `behaviour`. Appends `"verify"` to `lenses` only when `need` and the mode is `gate`. The orchestrator records exactly what it prints (SKILL:281-283). |
| `lens_problems(lenses, files, rnd)` | Requires `code, security`, plus `ui, ux` for rendered source (factory:1067-1072) | New parameter `plan=None`. Also requires `verify` when `plan["mode"] == "gate"` and `plan["kind"]` is `bug` or `behaviour`. |
| `cmd_set` | Checks `lenses:<N>` with `lens_problems` (factory:1957-1963); records them (factory:1972-1973) | When it records lenses: `plan = {**verify_plan(job), "mode": verify_mode()}` without `problems` and `surface`; pass it to `lens_problems`; store it as `d["verify"]`. The mode is a snapshot per round: a job reviewed in shadow is never gated after the fact, and both Macs read the same value. |

### 6.5 Verdict parsing and `INCONCLUSIVE`

`cmd_verdicts` (factory:1150-1175):

- The first-line check (factory:1164) accepts `VERDICT: INCONCLUSIVE` for
  the `verify` lens only.
- For the `verify` lens, after the existing HEAD and BASE checks, read
  `round-<N>/verify-result.json`:
  - missing, or its `head` or `verdict` differs from the review file:
    problem `not written by verify-collect`, exit 2. A hand-written review
    file never counts.
  - `INCONCLUSIVE` with `mode == "by-design"`: no problem. The row reads
    `verify INCONCLUSIVE allowed: not reproducible by design; the merge needs the owner's waiver`.
  - `INCONCLUSIVE` with any other mode: problem
    `INCONCLUSIVE: escalate (the spec says reproducible)`, exit 2.
  - `CHANGES`: exit 1, as for every lens (factory:1170-1171).

So `INCONCLUSIVE` is allowed only when the spec marked the job as not
reproducible by design, or the owner did (`verify_reproducible=no`). In
every other case the job escalates.

It never loops:

- The skill's rule for exit 2 is "re-run only those lenses once"
  (SKILL:322). For the `verify` row with the word `escalate`, the new skill
  text says: escalate DEFECT now.
- The helper also enforces it. `F verify-env` makes no new env when a
  collected result exists for that round and head (section 6.2, step 3):
  the result stands, and `F verdicts` gives the same answer again. It also
  refuses after `VERIFY_ATTEMPTS` with `fatal`, and a step that fails twice
  is an escalation (SKILL:140).
- The escalation is `KIND: DEFECT`: "a review not PASS on the branch head"
  (policy:79-82). The loop resumes it only after the owner removed the
  label (SKILL:624-629).

What the owner can do with such an escalation:

- Answer with better steps in a comment that starts with `Owner:`. The
  answer reaches the next verifier run as `answers.md` (section 4.1).
- Or accept that it cannot be reproduced: `F set <id> verify_reproducible=no`
  from their terminal, then remove the label. The next round records
  `INCONCLUSIVE` by design, and the merge then needs the waiver.

### 6.6 `approval_problems` and `F evidence`

`approval_problems` (factory:1677-1704):

- Pass `d.get("verify")` to `lens_problems` (factory:1699).
- In the loop (factory:1700-1703), for the `verify` lens accept
  `VERDICT: INCONCLUSIVE` when `verify-result.json` has `mode == "by-design"`
  and its head is the current head. A PASS also needs
  `verify-result.json` with that head and `flip` true. Otherwise:
  `verify review is not PASS on head <head9>`.

`cmd_evidence` (factory:2604-2663) reads only the shared state, so both
Macs answer the same (state-design:217-227):

- Pass `job.get("verify")` to `lens_problems` (factory:2639-2642).
- In the loop (factory:2648-2653), for the `verify` lens:
  - verdict PASS on the PR head, and `verify_runs[<round>]` has that head
    and `flip` true: fine.
  - verdict INCONCLUSIVE on the PR head, `verify_runs[<round>].mode ==
    "by-design"`, and `job["verify_ok"] == "waived:<PR head>"`: fine.
  - INCONCLUSIVE by design without the waiver:
    `EVIDENCE: NONE verification is INCONCLUSIVE by design on PR head <head9>; the owner waives it (F set <job> verify_ok=waived)`.
  - anything else: `EVIDENCE: NONE verify review does not PASS on PR head <head9>`.
- A job with no `verify` field, or with mode `shadow` or `off`, is judged
  exactly as today. Open PRs are not affected by the rollout.

`scan_pr_body` (factory:1417-1422), called by the push preflight
(factory:1530), `pr-create` (factory:1794) and `pr-edit` (factory:1818):
new parameter `d`. When `d["verify"]["mode"] == "gate"` and the lens was
needed, `pr-body.md` must contain the line
`verify_runs[<round>]["pr_line"]` exactly. Otherwise the problem is
`pr-body.md lacks the line: <line>`. The orchestrator fixes its own
`pr-body.md` and retries (SKILL:451).

### 6.7 Job state, `set`, `reopen`, `gc`, `stats`, `doctor`

New shared fields (in the Linear document, state-design:36-53):

| Field | Written by | Meaning |
|---|---|---|
| `verify` | `cmd_set` with `lenses:<N>` | `{mode, kind, reproducible, reason, proof, spec_sha}` |
| `verify_runs.<round>` | `verify-collect`, `verify-env` (replay, by-design) | `{verdict, head, mode, proof, flip, overclaim, secs, runs, shots, pr_line}` |
| `verify_shadow.<round>` | the same, in shadow mode | the same, or `{skipped: <why>}` |
| `verify_ok` | the owner | `waived:<PR head>` |
| `verify_reproducible` | the owner | `no`, or absent |
| `verify_shots` | a session | number of verifier screenshot states posted to Linear |
| `model_verify` | a session | the verifier's model id, like the other roles (SKILL:128-133) |

Each entry is about 300 bytes. The document stays far under the 16 KB
target (state-design:278). No path and no port goes into it
(state-design:69-71). Machine-local: the private records, the verify
folders, the worktrees and the `verify/` folder of the job.

| Function / constant | Today | Change |
|---|---|---|
| `HELPER_KEYS` | factory:1857-1858 | add `verify`, `verify_runs`, `verify_shadow` |
| `OWNER_KEYS` | factory:1861-1862 | add `verify_reproducible` |
| `WAIVABLE` | `pr_review, screenshots` (factory:1863) | add `verify_ok`. The existing waiver code stores `waived:<PR head>` and refuses a session (factory:1930-1940). |
| `SESSION_KEYS` | factory:1866 | add `verify_shots`; in `session_set_problem`, digits only, as for `screenshots` (factory:1897-1898) |
| `MODEL_KEY` | `model_[a-z]+` (factory:1867) | no change; `model_verify` matches |
| `cmd_reopen` | clears `pr_review, pr_review_changes, screenshots` when the code may change (factory:2151-2152) | also clear `verify_ok` and `verify_shots` |
| `doc_bodies` | group `reviews` = `round-*/review-*.md`, `pr-review-*.md` (factory:475) | add `round-*/shadow-*.md` |
| `cmd_gc` | removes `canary-*` and `review-*` worktrees older than a day (factory:2450-2454) | also `verify-*` worktrees and `VERIFY_DIR/*` folders older than a day; private records of jobs in `DONE` |
| `cmd_stats` | per lens review counts, canaries (factory:2373-2396) | add a `verify` block from `verify_runs` and `verify_shadow` of all jobs: counts per verdict and mode, agent-mode INCONCLUSIVE rate, overclaims, median and p90 `secs`, runs per result, share of jobs per `kind`, and the agreement table of section 8.2. Add `fooled` and `no-repro` to the canary counters (factory:2391). |
| `cmd_budget` | prints and exits (factory:2555-2601) | split out `budget_state() -> dict`; `cmd_budget` prints it; `verify-env` calls it |
| `cmd_sheets` | pairs `<state>-before.png` / `-after.png` in `screenshots/` (factory:2162-2182) | flag `--verify`: source `<job>/verify/screenshots/`, output `<job>/verify/screenshots/sheets/` |
| `cmd_doctor` | host, key, Linear (factory:2998-3010) | add `verify_mode`, `uv`, `corepack`, and whether Chromium is in the Playwright cache |
| `summary` | attachment subtitle (factory:363-376) | add `verify <verdict>` for the current round, when recorded |
| `main` | dispatch (factory:3013-3054) | add `verify-env`, `verify-run`, `verify-collect`, `verify-mode` |
| module docstring | command list (factory:11-88) | add the four commands |

New command `verify-mode [off | shadow | gate]`: without an argument it
prints the mode. With one it writes `verify.mode`, and only for the owner at
their terminal (`is_owner`, factory:635-643). The file is per Mac, like
`xmodel.off` (factory:134). Set it on both Macs.

### 6.8 Exit codes

No new exit code. The existing meanings hold (SKILL:49-58):

| Command | 0 | 1 | 2 |
|---|---|---|---|
| `verify-env` | env made, or result recorded (replay, by-design) | nothing to run; `fatal: true` means gate mode cannot go on | usage |
| `verify-run` | the run happened (read `last-run.json`) | refused: budget, a dirty worktree, an env failure | bad `repro.json` or overlay |
| `verify-collect` | collected, any verdict | nothing to collect | invalid draft: one more attempt |
| `verdicts` | all PASS (or verify INCONCLUSIVE by design) | a CHANGES | incomplete, stale, or verify INCONCLUSIVE that must escalate |
| `decisions` | no decision needed | decisions needed | a section is missing or malformed, now also `Verification` |

3, 4, 5 and 6 keep their meaning for `verify-env` and `verify-collect`.
`verify-run` never returns 3, 4 or 5: it touches neither a lease, Linear nor
GitHub.

### 6.9 Text changes outside the helper

**`swe-factory/SKILL.md`**

1. Pieces (SKILL:21-22): add `verifier` to the agent list. Add one bullet:
   "The verify lens: `factory-verifier` proves a behaviour change on base
   versus head. The helper runs its reproduction and computes the verdict."
2. What a session may `F set` (SKILL:71-78): add `verify_shots=<number>`.
   Say that `verify_ok` and `verify_reproducible` are the owner's.
3. Roles (SKILL:130-131): add `verify`.
4. Step 2b table (SKILL:186-190), row for exit 2: "a section
   (`Decisions needed` or `Verification`) is missing or malformed".
5. Step 4 (SKILL:271-276): after `F set ... lenses:<N>=...`, add:

   ```
   F verify-env <id> <N>
   ```

   | Result | Action |
   |---|---|
   | exit 0, `"run": "agent"` | spawn `factory-verifier` in the same message as the other lenses, with exactly the printed fields (section 4.1). Then `F set <id> model_verify=<model id>`. |
   | exit 0, `"run": "none"` | nothing to spawn; the result is recorded |
   | exit 1, no `fatal` | go on without it |
   | exit 1, `"fatal": true` | run it once more; a second one escalates DEFECT with its `why` |

   After every lens returned, and before `F verdicts`:

   ```
   F verify-collect <id> <N>
   ```

   Exit 2 (`VERIFY: INVALID`): run `F verify-env` and the verifier once
   more, then collect again. Exit 1: nothing was collected; go on.
   Never pass the verifier the job folder, the job id, or any other field.
6. Verdicts table (SKILL:318-322): add under exit 2: "the `verify` row says
   `escalate`: escalate DEFECT now (step 7); never re-run the verifier".
7. Step 4b (SKILL:341-371): next to `F canary <id>`, run
   `F verify-env <id> canary`. Exit 1: no verifier canary this time. Exit
   0: spawn a fresh `factory-verifier` with the printed fields, in the same
   message as the approver, and give it nothing more. When it returned, run
   `F verify-collect <id> canary`. Never record `model_verify` from it
   (section 8.4).
8. Step 6.1 (SKILL:426-428, 430-439): under `## Review`, add the line
   `F show` gives as `verify_runs.<round>.pr_line`, verbatim. Under
   `## Provenance`, add the row `Verification | <model_verify, or "replay", or "by design">`.
9. Step 6.4 (SKILL:482-497): when `F sheets <id> --verify` prints sheets,
   upload them the same way and post one more comment: `Factory verifier
   screenshots for #<pr> (base on the left, head on the right):`. Then
   `F set <id> verify_shots=<number of states>`.
10. Resuming, phase `review` (SKILL:551): "`F verify-env` hands back an env
    that is still running (`"resumed": true`): spawn the verifier with it."
11. Unattended differences (SKILL:720-733): "A draft PR whose verify result
    is INCONCLUSIVE by design notifies: `Factory: <GOO-n> → draft PR #<n>,
    needs your verification waiver`."

**`swe-review/SKILL.md`**

- Section 6, Screenshots (review:338-347): the same upload for
  `F sheets <id> --verify` when `verify_shots` is unset.
- Section 7, digest (review:355-356), under "Needs your decision": each
  `pr-open` job whose `verify_runs.<round>.verdict` is `INCONCLUSIVE` and
  whose `verify_ok` is not `waived:<PR head>`: `#<pr>: not reproduced
  (<reason>); waive from your terminal (F set <id> verify_ok=waived), or
  answer with steps`.

**`nous-merge-loop/SKILL.md`**: no change. It asks `F evidence` at every
tick and holds a PR on `EVIDENCE: NONE` (merge:40-58).

**`factory-approver.md`**

- approver:59-60 becomes: "Every review file in the final round is
  `VERDICT: PASS`, its `HEAD:` line equals `git rev-parse <branch>`, and no
  Note in them describes a real problem. One exception:
  `review-verify.md` may be `VERDICT: INCONCLUSIVE` when its `MODE:` line
  is `by-design`. Ignore `shadow-*.md` files."
- Add to the APPROVE list: "When `review-verify.md` is PASS, read its
  `## Reproduction files` against the spec's `## Verification`. A
  reproduction that does not assert the behaviour the spec names is a
  DEFECT."

**`factory-reviewer-code.md`**, add under "What to look for"
(reviewer-code:53-69):

> **Verification plan**: the spec says `Kind: none` but the diff changes
> what a user, an API client or a CLI user observes; or it says
> `Reproducible: no` where a pytest, vitest or Playwright proof with
> fixtures looks possible. Either is a finding. Never read
> `review-verify.md` or `shadow-verify.md` in this round's folder.

**`factory-builder.md`**: the paragraph in section 5.

**`factory-spec-writer.md`**: section 3.1.

**`policy.md`**: the P6 sentence in section 3.2.

**`LINEAR-STATE-DESIGN.md`**: add the fields of section 6.7 to the field
table, and `verify-run` to the "Local tools" row (state-design:215).

**`gh-guard`** (optional hardening, open decision D9): its factory-worktree
pattern covers only `factory-<date>-<slug>` folders (gh-guard:143). Add
`verify-<token>-(base|head)` and `review-<token>`, so a push from one of
them is denied like a push from a job worktree.

---

## 7. Evidence handling

- **Logs.** Each invocation writes its combined output to
  `evidence/run-<n>-<side>-<k>.log` and its reporter JSON beside it. They
  end up in `<job folder>/verify/round-<N>/evidence/`. They stay on the home
  Mac (state-design:55-61). The failure lines that matter are in
  `review-verify.md`, which Linear holds.
- **Screenshots.** The verifier's Playwright run writes
  `<side>/shots/<state>.png`. `verify-collect` copies each state that has
  both sides to `<job folder>/verify/screenshots/<state>-before.png` (base)
  and `<state>-after.png` (head). `F sheets <id> --verify` builds the same
  side-by-side sheets as for the builder's pairs (factory:2162-2182). The
  orchestrator uploads them to the Linear issue with `prepare_file_upload`
  and `F put-upload`, exactly as today (SKILL:482-497). `put-upload` sends
  only files under the factory folder (factory:2188-2190). Linear is
  private. Nothing is uploaded to GitHub.
- **The verifier's screenshots are not a gate.** The existing `screenshots`
  gate for UI changes stays as it is (factory:2643-2647). `verify_shots`
  only records that the upload happened, so no pass posts them twice.
- **GitHub.** One line in the PR body, written by the helper and scanned
  like the rest of the body (factory:1417-1422):
  - PASS: `Verification: reproduced on base <base9>, fixed on <head9> (<runner>, <n> test(s)).`
  - by design: `Verification: not reproduced (<reason>); waits for the owner's waiver.`
  It holds no path, no model name and no session link, so it passes `scan`
  (factory:1357-1376). The verifier's model appears only in `## Provenance`
  (factory:1352-1354). No PR comment, no commit and no attachment is added.
- **Nothing of the verifier is ever committed.** Its worktrees are detached
  and removed. `F push` publishes only the job branch (factory:1740).

---

## 8. Rollout

### 8.0 Install

1. Build `bin/factory.next`, the plugin, the templates, the agent file and
   the text changes. Run the helper tests (section 9). Build order:
   (a) the plan, `decisions`, `lenses`, `verify-mode`;
   (b) `verify-env`, `verify-run`, `verify-collect` with pytest;
   (c) the gates: `verdicts`, `approval_problems`, `evidence`, the PR line;
   (d) vitest, Playwright, `sheets --verify`;
   (e) replay;
   (f) canary, backtest, `stats`.
2. Install on both Macs. `F doctor` on each must show the same
   `verify_mode` and Chromium present. A Mac with the old helper would
   ignore the `verify` field in `F evidence`, so no Mac may run the merge
   loop with the old helper once any job is gated.
3. `F verify-mode off` (the default). Nothing changes yet.

### 8.1 Stage 0: spikes and a backtest by hand

The blueprint says to run the verifier by hand on a few PRs before it
becomes a required step (blueprint:354, blueprint:365).

- **Spike S1.** In a verify worktree with linked `node_modules`, start
  `next dev` through the template config. If it fails on the link, set
  `VERIFY_LINK_NODE_MODULES["playwright"] = False` (a real
  `pnpm install --frozen-lockfile --prefer-offline` per worktree).
- **Spike S2.** Confirm the JSON shapes of the pinned vitest (`^3.2.6`,
  repo:frontend/package.json:123) and Playwright (`^1.59.1`,
  repo:frontend/package.json:83) reporters against the classifier, with one
  passing, one assertion-failing and one import-failing test each.
- **Backtest.** `F verify-env <job> backtest` works on a parked or merged
  job: base `base_sha`, head `pushed_head` (fetched with
  `git fetch origin pull/<pr>/head` when the branch is gone). It writes no
  Linear state and takes no lease. `F verify-collect <job> backtest`
  appends the result to `verify-backtest.jsonl`. Run it on three merged
  fix PRs: one backend, one frontend logic, one rendered UI. Their specs
  have no `## Verification` section, so the verifier works from the
  acceptance criteria (section 4.3, step 1).
- Exit: all three reach a final verdict, with no leftover worktree,
  process or port.

### 8.2 Stage 1: shadow mode

`F verify-mode shadow` on both Macs. The spec writer now writes the section
and `F decisions` validates it. The verifier runs in every round of every
job that needs it. Its result goes to `shadow-verify.md` and
`verify_shadow`. It gates nothing: the builder, the approver, `F verdicts`,
`F push` and `F evidence` never see it.

Run it for **N = 10 jobs** that needed the verifier with `Reproducible:
yes`, at least 2 of them with `Proof: playwright`.

Metrics, all from `F stats`:

| Metric | How | Target for gating |
|---|---|---|
| Agreement with the other lenses | per round, a 2 x 2 table: verify PASS or not, against "every other lens PASS" or not | reported; the owner reads every round where the others passed and verify did not |
| False alarms | shadow CHANGES or agent INCONCLUSIVE on a head that later merged with no fix to that behaviour | at most 2 of 10 jobs |
| Agent-mode INCONCLUSIVE rate | agent INCONCLUSIVE / agent runs | at most 20 % |
| By-design rate | `Reproducible: no` jobs / jobs with kind bug or behaviour | reported; over 30 % means the proof types are too narrow (open decision D5) |
| Overclaims | drafts that said PASS without a flip | reported; the helper already overrules each |
| Time | `secs` per run: median and p90, agent and replay apart | agent median at most 15 min, p90 at most 30 min |
| Cost | `runs` per result, and the session's five-hour usage percentage at `verify-env` and at `verify-collect` | reported as an upper bound: other lenses run in the same window |
| Hygiene | leftover `verify-*` worktrees, verify folders and dev-server processes after each job | zero |
| Kind share | jobs per `Kind` | reported; a jump in `none` needs a look |

### 8.3 Stage 2: gating

The owner switches when the targets hold and the verifier canary passed
three times (8.4): `F verify-mode gate` on both Macs.

- New rounds record `verify.mode = gate`. From then on `F set lenses`,
  `F verdicts`, `F push` and `F evidence` enforce the lens.
- Jobs already open as PRs keep their recorded mode. Nothing is gated after
  the fact (section 6.4).
- Back out with `F verify-mode shadow` or `off`. New rounds then stop
  requiring the lens. A PR that is stuck on a gated result is released by
  the owner's `verify_ok=waived`.
- Review after 20 gated jobs: turn on `VERIFY_COMMITTED_FLIP` when the
  reported committed-test results had at most 10 % false alarms.

### 8.4 A canary for the verifier itself

Purpose: catch a verifier whose reproduction does not depend on the fix.

`F verify-env <job> canary`, at step 4b, after `F verdicts` exited 0:

- Due when fewer verifier canaries were scored than
  `ceil(jobs with an agent-mode verify result / VERIFY_CANARY_EVERY)`, the
  same pacing as the reviewer canary (factory:2249-2254). Not due, or the
  budget says WAIT: `{"due": false}`, exit 1.
- The job's phase is `review` or `approve`, and its final round has a
  verify PASS (gate or shadow).
- It needs a diff with at least one test file and at least one other file.
  Otherwise `{"due": true, "made": false}`, exit 1.
- It never replays: `repro/` starts empty, so the agent writes its own
  reproduction.
- It plants a **revert of the fix**: a detached worktree at the head, then
  every changed path that is not a test file (`TEST_FILE`,
  factory:2224-2225) is set back to its base content, or removed when the
  base lacks it. The last commit is amended, so the log looks the same, as
  the reviewer canary does (factory:2284-2285). The tests of the change
  stay. The fix is gone.
- It prints the same fields as a real run. The orchestrator spawns a fresh
  `factory-verifier` with them and nothing more, as for the canary reviewer
  (SKILL:366-367).

`F verify-collect <job> canary` scores it and writes nothing into the job:

| Final verdict on the planted head | Result |
|---|---|
| CHANGES (reproduced on the base, still fails) | `caught` |
| INCONCLUSIVE (could not reproduce at all) | `no-repro` |
| PASS (the "proof" passes without the fix) | `fooled` |

One row goes to `canaries.jsonl` with `lens: "verify"` and
`op: "revert-fix"`, beside the reviewer canaries (factory:2352-2354). The
score never changes the job's outcome (SKILL:370). A `fooled` result is
reported to the owner with the reproduction, and blocks the switch to
gating until it is explained.

---

## 9. Tests and acceptance criteria

### 9.1 Helper tests

Add to `tests/test_factory.py`, with the existing helpers: `FakeLinear`
(tests:30), the `jobs` fixture (tests:95), `make_job` (tests:116),
`as_owner` (tests:134), `sh` (tests:527), `evidence_job` (tests:1256) and
`git_repo` (tests:1469). `FakeLinear` gets an `issue_labels` method. Fake
the runners by monkeypatching `run_group`, except in the smoke tests.

Plan and lens selection:

1. `test_verification_section_parses_every_field`: a full section gives
   kind, reproducible, reason, proof, surface and a stable `spec_sha`.
2. `test_verification_section_problems` (parametrized): unknown kind; `yes`
   without steps; `yes` with proof `none`; `no` without a listed reason;
   `none` without `Why not`.
3. `test_decisions_exit_2_without_verification_when_mode_is_not_off`: exit
   2 in shadow and gate; exit 0 in `off` for the same spec.
4. `test_decisions_refuses_kind_none_on_a_bug_labelled_issue`: label `Bug`
   and `Kind: none` exit 2; Linear down exits 4.
5. `test_lenses_lists_verify_only_in_gate_mode`: gate adds the lens; shadow
   prints the plan without it; `Kind: none` never adds it.
6. `test_set_lenses_refuses_a_round_without_verify_when_needed`: exit 1 in
   gate mode; accepted in shadow; the plan is stored as `d["verify"]`.
7. `test_mode_snapshot_is_per_round`: a round recorded in shadow stays
   ungated after the mode file says gate.
8. `test_verify_mode_only_the_owner_sets_it`: a session gets exit 1.

Env, run, collect:

9. `test_verify_env_creates_two_detached_worktrees_with_neutral_names`:
   real git repo; base and head are at the right commits; neither path nor
   the folder holds the job id.
10. `test_verify_env_folder_holds_only_spec_and_answers`: no `build.md`, no
    review, no decision is copied.
11. `test_verify_env_by_design_writes_inconclusive_without_an_agent`.
12. `test_verify_env_refuses_a_second_run_on_a_collected_head`.
13. `test_verify_env_resumes_a_running_env_and_replaces_a_stale_one`.
14. `test_verify_env_shadow_skips_on_budget_wait_and_gate_does_not`.
15. `test_verify_run_refuses_an_overlay_path_that_exists_on_either_side`.
16. `test_verify_run_refuses_a_worktree_changed_outside_the_overlay`.
17. `test_verify_run_passes_no_session_environment_to_the_runner`: a fake
    secret in `os.environ` is absent from the child's environment.
18. `test_verify_run_stops_at_the_run_and_wall_limits`.
19. `test_flip_needs_assert_fail_twice_on_base_and_pass_twice_on_head`
    (parametrized): import error on base; collection error; base passes;
    head fails; flaky base (fails once); a skipped head; a test that passes
    on base and fails on head. Only the clean case flips.
20. `test_classify_pytest_real_plugin_smoke`: real pytest through `uv run`,
    with the cases the prototype covered.
21. `test_classify_vitest_and_playwright_reports`: recorded JSON fixtures
    from spike S2.
22. `test_playwright_flip_needs_a_screenshot_pair`.
23. `test_collect_verdict_follows_the_runs_not_the_draft` (parametrized over
    the table in section 4.6); `overclaim` is recorded.
24. `test_collect_invalid_draft_exits_2_once_then_records_inconclusive`.
25. `test_collect_changes_when_the_change_has_no_test_file`, with the
    helper's finding text.
26. `test_committed_flip_is_reported_and_gates_only_when_switched_on`.
27. `test_collect_moves_files_and_removes_worktrees_and_folder`.
28. `test_shadow_result_goes_to_shadow_file_and_never_to_verdicts`.
29. `test_replay_pass_needs_no_agent_and_replay_failure_falls_back_to_one`.
30. `test_replay_is_skipped_when_the_spec_section_changed`.

Gates:

31. `test_verdicts_accepts_inconclusive_only_by_design`: by design exits 0;
    an agent INCONCLUSIVE exits 2 with `escalate`; `INCONCLUSIVE` on
    another lens is malformed.
32. `test_verdicts_refuses_a_verify_review_not_written_by_collect`.
33. `test_verdicts_rejects_a_stale_verify_head`.
34. `test_push_needs_verify_pass_on_the_head_when_gated`
    (`approval_problems`).
35. `test_evidence_needs_verify_pass_or_a_waived_by_design_result`: PASS on
    the head is OK; an older head is not; by design needs
    `verify_ok=waived:<head>`; a waiver for an older head is not enough.
36. `test_evidence_unchanged_for_jobs_without_a_verify_plan`.
37. `test_evidence_same_on_both_macs_with_verify`: two hosts, one
    `FakeLinear`.
38. `test_only_the_owner_sets_verify_ok_and_verify_reproducible`.
39. `test_reopen_clears_the_verify_waiver`.
40. `test_pr_body_needs_the_verification_line_when_gated`.

Canary, cleanup, hygiene:

41. `test_verify_canary_reverts_non_test_files_and_keeps_tests`: real git
    repo; the planted head's diff over base holds test files only.
42. `test_verify_canary_scores_caught_no_repro_and_fooled`.
43. `test_backtest_writes_no_linear_state`.
44. `test_gc_removes_old_verify_worktrees_and_folders`.
45. `test_stats_reports_verify_and_shadow_counts`.
46. `test_agent_files_pin_no_model`: no `factory-*.md` in the agents folder
    has a `model:` frontmatter line.
47. `test_cli_prints_help` (tests:714) still passes with the new commands
    in the docstring.

Every existing test keeps passing.

### 9.2 Acceptance criteria for the adoption

1. With mode `off`, a full job runs exactly as today. `F evidence` answers
   as before for every open factory PR.
2. In shadow mode, a bug-fix job ends with `shadow-verify.md` in its final
   round, a `verify_shadow` entry in `F show`, and no leftover worktree,
   folder or process.
3. In gate mode, a bug-fix job cannot be pushed without `verify` PASS on
   its head: `F push` prints `PUSH: REFUSED` and names the lens.
4. In gate mode, `F evidence <pr>` prints `EVIDENCE: NONE` when the PR head
   moved after the verify result, and when a by-design result has no
   waiver.
5. A planted revert of a fix yields a final verdict of CHANGES, three times
   out of three.
6. A draft that says PASS on a reproduction that never failed on the base
   yields INCONCLUSIVE, with `overclaim` recorded.
7. The verifier's prompt and folder never contain the job id, the job
   folder path, `build.md` or another lens's review.
8. No home path, email, session link or model name from the verifier
   reaches GitHub. The PR body gains one line and one Provenance row.
9. An unattended loop meets every verifier outcome with a rule: go on,
   rework (bounded by the round cap, factory:137), or escalate. No outcome
   leaves it retrying.
10. `F show`, `F evidence` and `F stats` give the same verify answers on
    both Macs.
11. No verifier process receives a credential: its environment is built
    from nothing, the pytest plugin blocks non-loopback sockets, and the
    Playwright fixture blocks non-local requests.

---

## 10. Risks and open decisions

### Risks

- **R1 Flaky reproductions.** A test that fails by chance on the base looks
  like a proof. Mitigation: two runs per side, and both must agree
  (section 4.5).
- **R2 `next dev` with linked `node_modules`.** Next 16
  (repo:frontend/package.json:56) may refuse a link that leaves the
  project. Mitigation: spike S1 decides link or install before any job
  depends on it.
- **R3 Disk.** Each built venv is about 1.5 GB as `du` counts it, and this
  Mac has run out of disk before. Mitigation: reuse the job's venv when the
  requirement files did not change; `VERIFY_MIN_FREE_GB`; `F gc`.
- **R4 Time and rounds.** The verifier adds up to 45 minutes to round 1,
  and a verify CHANGES uses a round of a cap of 3 (factory:137). More jobs
  may escalate at the cap in the first weeks. Mitigation: replay in later
  rounds; shadow data before gating; the owner can raise `max_rounds`
  (factory:1861-1862).
- **R5 Clean context is partly an instruction.** The prompt and the folder
  carry nothing of the builder, but the agent has Bash and could read
  `~/.claude/factory/jobs/`. Mitigation: the agent file forbids it; the
  verdict does not depend on the agent's opinion anyway, only on runs of a
  reproduction that must fail on the base.
- **R6 The spec writer marks too much as `none` or not reproducible.**
  Mitigation: the `Bug` label rule, the code reviewer's check, the kind
  share in `F stats`, and the owner's waiver on every by-design result.
- **R7 A reproduction that proves something else.** A flip shows that some
  assertion changed, not that it is the spec's behaviour. Mitigation: the
  approver compares the reproduction with the spec (section 6.9); the
  canary catches reproductions that do not depend on the fix.
- **R8 The permission classifier refuses `F verify-run` from a subagent.**
  No factory agent calls the helper today. Mitigation: test it in stage 0.
  A refusal makes the draft INCONCLUSIVE with the reason, which escalates
  in gate mode; it is never worked around (SKILL:732-733).
- **R9 Two helper versions.** An old helper on one Mac ignores the gate.
  Mitigation: install on both before `gate` (section 8.0); `F doctor`
  shows the mode.
- **R10 UI behind sign-in.** Version 1 proves rendered UI on fixture pages
  and public pages only. Real pages need a Supabase session
  (repo:frontend/src/lib/supabase/middleware.ts). Such jobs become
  `Reproducible: no (needs-live-service)` until D5 is done.

### Open decisions, each with a recommendation

- **D1 Does a by-design INCONCLUSIVE need the owner's waiver before merge?**
  Recommended: yes. The blueprint's rule is that an unreproduced bug proves
  nothing about the fix (blueprint:253-254), and the merge loop merges only
  on positive evidence (merge:44-51). Review the rate after 20 jobs.
- **D2 Where does "the issue gives no way to verify" go?** Recommended: one
  sentence added to P6 (section 3.2); no helper change. The alternative is a
  new rule P8, which needs `RULE_ID`, `RULE_JOIN` and `cited_rules` to
  accept 8 (factory:1004-1032).
- **D3 Must a committed test flip, or only exist?** Recommended: exist at
  first, report the flip, gate on it after 20 gated jobs with at most 10 %
  false alarms.
- **D4 Shadow length and targets.** Recommended: 10 jobs and the targets of
  section 8.2. Fewer jobs give no rate worth reading.
- **D5 Real pages behind sign-in.** Recommended: a later step. The repo has
  a mocked-auth precedent to build on
  (repo:frontend/e2e/nous-flows/mock-project-identity-harness.mjs:1-30).
  Do it when the by-design rate for UI jobs is over 30 %.
- **D6 Keep the strict "right reason" for new behaviour?** A feature with
  no existing surface cannot fail by assertion on the base. Recommended:
  keep it strict; such jobs are `no-existing-surface` and wait for the
  waiver. Relax only with data.
- **D7 May the builder read the verifier's reproduction?** Recommended:
  yes. Clean context is needed from builder to verifier, not the other way.
  It saves a round.
- **D8 Do the builder's before/after screenshots stay?** Recommended: yes
  for now. After 20 gated UI jobs, consider letting the verifier's pairs
  satisfy the `screenshots` gate (factory:2643-2647).
- **D9 Extend `gh-guard` to verify and canary worktrees?** Recommended:
  yes; it is one pattern (gh-guard:143).
- **D10 Every round, or the final round only?** Recommended: every round,
  with replay. The findings then reach the builder with the other lenses'
  findings.
- **D11 Canary cadence.** Recommended: 1 in 4 verified jobs, like the
  reviewer canary (factory:2215). Drop to 1 in 10 after 10 `caught` in a
  row.

---

## 11. Roadmap appendix

**Per-edit lint and builder-stop related tests, scoped to factory worktrees
(layers 1 and 2).** A `PostToolUse` hook on `Edit|Write` that acts only when
the edited path is inside a factory job worktree: `ruff`, `black --check`
and `isort --check` for a Python file, `eslint` for a TypeScript file, exit
2 to hand the error back (blueprint:97-140). A `SubagentStop` hook for the
builder that runs the tests related to its changed files (`vitest related`,
and the changed pytest files) and blocks the stop while they fail
(blueprint:142-174). Scoping matters: the owner's own sessions must not pay
for it. The hooks in `~/.claude/settings.json` today are `PreToolUse` guards
and one `SessionStart` hook; none runs after an edit. This removes the most
common CI failures before review (brief:103), but it proves nothing new. It
comes second because it is cheap and cuts review rounds, which the verifier
makes more valuable.

**Integration bisect when develop goes red (layer 5, light).** The review
loop already files a bug when a failure is confirmed on `origin/develop`
(review:197-222). Add `F bisect <job or test>`: a detached worktree,
`git bisect start origin/develop <last green>`, and `git bisect run` with
the verifier's runner code and classifier (blueprint:293-301). The first bad
merge maps to a factory job through its `pr`, and the reproduction goes back
to that job's issue. No virtual machines and one operating system. It comes
third because it needs the runner, the venv handling and the classifier this
spec builds, and its value grows with the merge rate.

**Parallel jobs gated on non-overlapping files.** `F init --parallel`
exists, and autonomous mode never passes it (factory:794-819,
SKILL:157-159). Add a `## Scope` field to the spec with the files and shared
contracts a job will touch (blueprint:63-65), and a helper check that
refuses a second job when its scope overlaps an active job's scope or its
actual changed files (factory:1075-1077), or when both touch a shared
contract such as `backend/openapi.json`, the generated API types, a
migration or a lockfile (blueprint:87, blueprint:340). Ports, venv disk and
the usage limits (factory:2550) cap the number of workers. It comes last
because it multiplies the load on every gate.

**Why this order.** The blueprint builds hooks before the verifier
(blueprint:351-354). The factory already has other forms of layers 1 to 3:
the builder runs the repo's gates (builder:71-79), the reviewers re-run them
(reviewer-code:44-49), and required CI checks hold the merge
(merge:73-76). It has nothing that compares base and head behaviour. So the
verifier closes the largest gap first. Hooks then make each round cheaper.
Bisect needs the verifier's runner. Parallel jobs come only when one job at
a time is trustworthy and a bad merge can be found.
