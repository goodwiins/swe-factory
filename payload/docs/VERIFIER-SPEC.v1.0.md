# Factory verifier: design spec (blueprint Layer 4)

Status: final spec for the owner's decision, 2026-11-25. Nothing is
implemented yet. Two critics reviewed the first draft (feasibility, and
wrong PASS / wrong CHANGES). Every blocker and major issue they raised is
folded in; "Review notes" at the end says where this spec departs from a
critic's proposed fix, and why.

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
| `gh-guard:N` | `~/.claude/factory/bin/gh-guard` |
| `blueprint:N` | the "7 layers of verification" page the owner chose Layer 4 from |
| `repo:<path>:N` | the target repo at `origin/develop` `470030e93` |
| `M1` to `M18` | a fact measured on this Mac for this spec (table below) |

`F` is the helper, as in the skills (SKILL:29).

### Measured facts

Each row was run on this Mac on 2026-11-24 or 2026-11-25, in scratch
folders, on an exported copy of `origin/develop` `470030e93` or on a toy
repo. The target repo was not changed. The probe scripts and their outputs
are in the scratchpad folder beside this spec (`scratch-draft`,
`scratch-feasibility`, `scratch-wrong-pass`, `scratch-final`); the spec does
not depend on them.

| Id | What was run | Result |
|---|---|---|
| M1 | `corepack pnpm@10.18.2 install --frozen-lockfile --prefer-offline` in an exported tree | exit 0 in 10 s, 1815 packages reused from the store, 0 downloaded. `node_modules` is 1.7 GB as `du` counts it; the store hard-links files, so the real cost was under 1 GB. The repo sets `node-linker=hoisted` (repo:.npmrc:3). |
| M2 | `next dev` (Next 16, Turbopack) in a tree whose `node_modules` folders are symlinks to another worktree's | fails: `Could not find the Next.js package (next/package.json)`. Playwright's `webServer` timed out after 180 s. |
| M3 | `readlink frontend/node_modules/@nous/chat-runtime` in a job worktree | `../../../packages/chat-runtime`. Through a linked `node_modules`, both sides would import the job worktree's copy of the workspace packages (repo:frontend/package.json:12, repo:pnpm-workspace.yaml:1-6). |
| M4 | The Playwright template of section 6.3 after the install of M1: `next dev`, one mocked API route, one fixture page, one screenshot | works. One side takes 12 to 34 s including the dev-server start (20 s on a second start). `.next` is 369 MB after one side. No process listened on the port afterwards. |
| M5 | A fixture page that imports a module the tree lacks, then `expect(locator).toBeVisible()` | the page answers HTTP 500 and shows Next's "Build Error" dialog. The test fails with `Error: expect(locator).toBeVisible() failed`, the same text as a real failed assertion. The dev-server log holds `Module not found: Can't resolve '<module>'`. After that page was visited, an unrelated fixture page failed in the same dev server. |
| M6 | vitest 3.2 with the repo's own config and the JSON reporter, 12 failure shapes, 3 s | first line of `failureMessages[0]`, colour codes removed: chai `toBe`, `toThrow`, `toBeDefined`: `AssertionError: ...`. jest-dom matchers (`toBeInTheDocument`, `toHaveTextContent`), also inside `waitFor`: `Error: expect(...)...`. `getByRole` on a missing element: `TestingLibraryElementError: ...`. `findByText`: `Error: Unable to find ...`. A crash: `TypeError: ...`. A test timeout: `Error: STACK_TRACE_ERROR`. A missing module imported inside a test: `Error: Cannot find module ...`. A missing module imported at the top of the file: the file is `failed` with no test rows. **A missing named export gives no import error**: `expect(newHelper).toBeDefined()` fails with `AssertionError`. |
| M7 | The pytest plugin, prototype 3, against 15 reproduction shapes on pytest 9.2.0 | 5 honest shapes classify as `assert-fail` (plain `assert`, `pytest.fail`, `pytest.raises` "DID NOT RAISE", a mock's `assert_called_once`, a real `KeyError` crash caught as `KeyError` and re-raised with `pytest.fail`). 8 wrong shapes classify as `wrong-fail` (a missing module, a missing attribute and a new keyword argument, each re-raised as a failure; an `assert` inside production code; a respx "not mocked" error; a blocked network call the code swallowed; a raw `KeyError`; a raw `AttributeError`). 1 hole stays `assert-fail`: `assert hasattr(module, "new_name")`. The lint of section 6.3 refuses that one. |
| M8 | The first plugin (exception class only), 6 wrong shapes | all 6 classified `assert-fail` on the base, and 5 flipped on a head whose new function only raises `NotImplementedError`. This is why the class alone is not the rule. |
| M9 | `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote ip "localhost:*"))(allow network-outbound (remote unix-socket))(deny file-read* (subpath "<folder>"))' <command>` | a connection to a public address fails with `EPERM`, also from a child process and through `connect_ex`; a loopback connection works; reading a file under the denied folder raises `PermissionError`. pytest, vitest and Playwright with `next dev` and Chromium all ran under the network part of the profile (Playwright: 2 passed and 2 failed as designed, 11 s). |
| M10 | `env -i ... <command>` from a session's shell | refused by the `gh-guard` hook: it clears the session identity the owner check rests on. So the helper builds the child environment in `subprocess`, never with `env -i`. |
| M11 | One pytest invocation of one real test file, with this spec's argv and environment, in another job's venv on a base tree | 24.4 s. One existing job venv: 1.3 to 1.6 GB by `du`; 18 GB for all of them; pytest 9.2.0 on Python 3.11.13; no editable install of the repo. |
| M12 | One Playwright run in a fresh tree, then `git status` | `next dev` rewrote the tracked file `frontend/next-env.d.ts` (`./.next/types/routes.d.ts` became `./.next/dev/types/routes.d.ts`, plus one new import). The owner's primary checkout shows the same modification. |
| M13 | A parent that started a child with `start_new_session=True` (as `run_group` does, factory:1239-1240), then got `SIGTERM` | the child survived and was re-parented to pid 1. |
| M14 | vitest and one Playwright side with `HOME` set to an empty folder, a fixed `PATH`, `COREPACK_HOME`, `COREPACK_ENABLE_NETWORK=0`, `PLAYWRIGHT_BROWSERS_PATH`, `NEXT_TELEMETRY_DISABLED=1` | both ran: vitest 1.7 s, Playwright side 20.4 s. |
| M15 | `git status --porcelain --untracked-files=all` in a toy worktree after three changes | it showed nothing after `git checkout <other sha>` (the tree was then the other commit), nothing for an ignored `.env.local`, and nothing for a tracked file edited under `git update-index --assume-unchanged`. |
| M16 | Sizes | one checked-out tree 293 MB; 64 GB free; this Mac has two Node versions: `~/.local/bin/node` v22 and `/opt/homebrew/opt/node@24/bin/node` v24, and the repo needs 24.x (repo:frontend/package.json:7-9). |
| M17 | The test files under `frontend/src/**/__tests__` | 193 of 487 use jest-dom matchers; `frontend/src/test/setup.ts:2` loads them for every test. |
| M18 | Job worktrees on this Mac | 22; 17 have no `node_modules`; 15 have a venv; 5 touch the frontend. `origin/develop` has four folders under `frontend/app/visual-test`. |

Not measured: the token cost of one verifier run, the time of a venv
build, `tsc` on a reproduction file (spike S3), and Playwright under the
file-read part of the sandbox profile (spike S4). Stage 0 measures them
(section 8.1).

---

## 1. Goal and non-goals

**Goal.** Add one new check to every factory job that changes behaviour: a
separate agent, with a clean context, proves the change. It writes a
reproduction from the spec and the base code alone. The helper runs that
reproduction on the job's base commit and on the job's head. The proof
holds only when the reproduction fails on the base because an assertion
about the behaviour fails, and passes on the head, with the same files and
the same command on both sides. The result is one more review file, bound
to the head like every other review (SKILL:136-139).

The helper computes the verdict, and the agent's opinion never enters it
(blueprint:277-279). The verdict comes from a **confirmation run** the
helper makes itself, in two fresh worktrees the agent never saw, on a
reproduction whose hash the helper froze. The helper does not only look at
exit codes and exception names. It checks why a test failed: where the
assertion was raised, what is behind it, whether the page compiled, whether
the network was touched, and whether the reproduction still passes when the
fix is broken on purpose.

Today no step does this. The builder tests its own work (builder:104-119),
the reviewers re-run the builder's checks on the head only
(reviewer-code:44-49), and the approver spot-checks one criterion
(approver:54-56). Nothing runs on the base code.

**Non-goals.** This spec does not boot the whole app. There is no Docker on
this Mac, and no factory agent may use a live database, a cluster, AWS,
Infisical or secrets (brief:90). So it does not adopt the repo's own
`nous-verify` gate, which needs QA credentials and a booted backend
(repo:docs/engineering/verification.md:24-31). It does not change what CI
runs (policy:62-63 would make that an owner decision). It does not merge,
push or comment on GitHub; `F` stays the only writer (SKILL:112-119). It
does not replace the builder's screenshots or any existing lens. It does
not add blueprint layers 1, 2, 5, 6 or 7; section 11 says which come later.
It does not verify jobs that change no behaviour (docs, pure refactors,
config).

---

## 2. How the verifier fits the pipeline

### 2.1 Where it runs

It runs as a new lens named `verify`, inside each review round. It does not
run after the approver and not before the push.

Reasons:

- The lens machinery already does what a head-bound gate needs. `F verdicts`
  rejects a review whose `HEAD:` is not the branch head (factory:1166-1167)
  or whose `BASE:` is not the recorded base (factory:1168-1169).
  `approval_problems` refuses a push unless every recorded lens is PASS on
  the head (factory:1700-1703). `F evidence` refuses a merge unless every
  recorded lens is PASS on the PR head (factory:2648-2653).
- The approver reads every review of the final round (approver:37-39). As a
  lens, the proof is in front of the approver.
- A verifier finding reaches the builder in the same rework as the other
  findings (SKILL:329-333). A separate stage after the round would cost one
  more round each time, and the cap is 3 (factory:137).

The verifier never works in the job worktree. The code reviewer mutates
files there while it checks tests (reviewer-code:71-77), and the UI and UX
lenses run dev servers there (reviewer-ui:49-62). The helper creates
detached throwaway worktrees for the verifier, as `F canary` and
`F xreview` already do (factory:2273-2276), and each one gets its own
installed dependencies (M2, M3).

### 2.2 The round, with the new steps

```
F diffbase <id>                     (unchanged, SKILL:272)
F lenses <id>                       now also prints the verify plan
F head <id>
F set <id> phase=review round=<N> lenses:<N>=<what F lenses printed>
F verify-env <id> <N>               NEW, seconds: decides agent / replay / none / skip, makes the env
one message:
    code, security, (ui, ux)        the agent lenses, as today
    factory-verifier                when verify-env said "run": "agent"
    F xreview <id> <N>              background, as today
    F verify-prep <id> <N>          NEW, background, when "run": "agent"
    F verify-confirm <id> <N>       NEW, background, when "run": "replay"
after the verifier returned:
    F verify-confirm <id> <N>       NEW, background: the runs that decide
F verify-collect <id> <N>           NEW, seconds: verdict, review file, state, cleanup
F verdicts <id> <N>                 (unchanged call; new rules for the verify row)
```

Why three kinds of call. The Bash tool stops a foreground command after
120 s by default and 600 s at most. So:

- `verify-env` and `verify-collect` only decide, copy and write. They take
  seconds.
- `verify-prep` and `verify-confirm` install dependencies and run tests for
  minutes. The orchestrator starts them with `run_in_background: true`, as
  it does for `F xreview` (SKILL:289-294), and is told when they exit.
- `verify-run`, the agent's only way to run its reproduction, does one
  small step per call and ends within 540 s. The agent calls it with
  `timeout: 600000`.

From round 2 on, when the earlier round's reproduction already flipped,
`F verify-env` answers `"run": "replay"`: the helper runs the same
reproduction, from its own private copy, on the new head, and no agent
runs. A round that follows a "still fails on the head" finding always gets
an agent, and that agent must add a test the builder has not seen
(section 5).

### 2.3 Which jobs need it, and who decides

Three things decide, and none of them can drop the gate alone.

1. **The spec field decides the kind.** `## Verification` in `spec.md` has
   `Kind: bug | behaviour | none` (section 3). A refactor and a behaviour
   change can touch the same files, so the diff cannot tell them apart. The
   spec writer can.
2. **The helper pins the plan.** When `F decisions` lets the job go on to
   the build, it stores the parsed plan and a hash of the section as
   `verify_pin` in the shared state (section 6.4). Every later step uses
   the pin, never `spec.md`. A `spec.md` whose section no longer matches
   the pin is a DEFECT. Only a spec reopen (`F reopen --to spec`) re-pins.
   So no agent with the job folder can weaken the plan between rounds.
3. **The helper enforces the lens mechanically.** The rule goes into
   `lens_problems` (factory:1067-1072), next to the rule that already
   forces `ui,ux` on rendered frontend source. Its three callers then
   enforce it: `F set lenses:<N>` (factory:1957-1963), `approval_problems`
   (factory:1699) and `F evidence` (factory:2639-2642).

| Pinned plan | Mode `gate` | Mode `shadow` |
|---|---|---|
| `Kind: bug` or `behaviour`, `Reproducible: yes` | lens `verify` required; agent or replay | verifier runs, result recorded, no gate |
| `Kind: bug` or `behaviour`, `Reproducible: no (<reason>)` | lens required; one agent attempt anyway while the budget says GO (section 6.2, step 5): a flip is a PASS, anything else is `INCONCLUSIVE` / `MODE: by-design`, and the merge then needs the owner's waiver | the same, recorded, no gate |
| `Kind: none` (docs, pure refactor, config, test-only, CI) | not required, not run | not run |
| no pin: the job was created before the gate date | not required | not run |
| no pin: the job was created on or after the gate date | `F evidence` answers NONE: every such job needs a plan | not run |

Cross-checks that keep the plan honest:

- `F decisions` refuses a spec whose issue carries the Linear label `Bug`
  and whose `Kind` is not `bug` (section 6.4). The review loop already files
  base-branch bugs with that label (review:207-208).
- The reason `no-runner` counts only when no changed file is under
  `backend/` or `frontend/`. Otherwise the helper treats the job as
  reproducible (section 6.4).
- The code reviewer checks the plan against the diff. A dispute is a header
  line, `VERIFY-PLAN: DISPUTED`, which `F verdicts` turns into an
  escalation back to the spec. It is never a finding for the builder, who
  cannot change `spec.md` (section 6.5).
- `F stats` reports the share of jobs per kind, and how often a by-design
  job was reproduced anyway (section 6.7).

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
  (repo:frontend/app/visual-test/chat-mobile-controls/page.tsx:6). A new
  fixture page may import only modules that exist on the base code: a page
  that does not compile on the base answers HTTP 500, which proves nothing
  (M5). Such a change is `Reproducible: no (no-existing-surface)`.
- The `Surface` must exist on the base code. The proof must fail on the base
  by an assertion, never by a missing import or a missing symbol. For new
  behaviour, drive something that already exists: an API route that answers
  404 today, a page that lacks the element today. When the proof is
  `playwright` and the surface is a page that answers 404 on the base, end
  the line with `(404 on the base)`; the helper accepts a 404 document only
  then.
- `Reproducible: no` needs a reason from the list:
  `needs-live-service` (a real database, cluster, cloud or secret),
  `timing-or-load` (a race or a load effect no deterministic test shows),
  `no-existing-surface` (nothing on the base can be driven to an assertion),
  `no-runner` (the code has no pytest, vitest or Playwright runner, such as
  `terminal/`, which uses `node --test`, repo:terminal/package.json:12).

### 3.2 When the issue cannot supply one

| Case | What the spec writer writes | What happens |
|---|---|---|
| The issue does not say what is wrong, or what right looks like, and the code does not settle it | One item under `## Decisions needed`, rule P6: "What is observed today, and what should be observed instead?" | The existing spec-stage question: `F decisions` exits 1, nothing is built, the owner answers (SKILL:180-215). This is the blueprint's "send it back" (blueprint:81). |
| The behaviour is understood but cannot be shown on this Mac | `Reproducible: no (<reason>)` and `### Why not` | The job is built. The verifier still tries once. Without a flip the lens records `INCONCLUSIVE` by design, and the merge waits for the owner's waiver (section 6.6). |
| The spec has no section, or a malformed one | (a spec-writer mistake) | Gate mode: `F decisions` exits 2; the orchestrator re-runs the spec writer once, then escalates DEFECT, as for a missing `Decisions needed` section (SKILL:190). Shadow mode: the problems are printed and recorded, and the exit code is what it is today. |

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
description: Factory review lens. Writes a reproduction of a job's change that fails on the base commit by an assertion; the helper runs it on base and head and turns the result into round-N/review-verify.md.
tools: Read, Grep, Glob, Bash, Write
---
```

No `model:` line. Factory agents run on the session model, and never on a
Fable model (SKILL:134-135, brief:94). A helper test enforces this for every
`factory-*.md` file (section 9). No agent file has such a line today.

### 4.1 What it receives

The orchestrator passes exactly the fields `F verify-env` printed:

```
Verify folder: <~/.claude/factory/verify/<token>>
Token: <token>
Base worktree: <.claude/worktrees/verify-<token>-<4 hex>>
Base SHA: <40-hex>
Round: <N>
Proof: <pytest | vitest | playwright>
```

There is no head in the prompt. The work has two phases, and the helper
enforces the order:

1. **Red.** The agent has the spec and the base code. It writes a
   reproduction and runs it on the base until the helper says it is red:
   it failed twice, by an assertion, for the right reason.
2. **Green.** The helper then freezes the reproduction's hash, creates the
   head worktree, and runs the frozen reproduction there. Only now does the
   agent learn the head worktree's path and see the change.

So the agent cannot tune a test against the head until some difference
appears, and it cannot copy the builder's test: when it writes the
reproduction, it has seen neither.

The verify folder holds what the helper put there, and nothing else:

- `spec.md`: a copy of the job's spec.
- `answers.md`: only the text under each `## The owner answered` heading of
  the job's `answers-*.md` files (policy:26-30). Those files also carry the
  approver's question and its "Why" (SKILL:659-668), which are written from
  `build.md` and the reviews; that text never reaches the verifier.
- `repro/`: empty in round 1. For `playwright` it holds the three helper
  templates (section 6.3).
- `prior/`: only in a round or attempt that follows an earlier
  reproduction: those files, and `prior/why.txt`, the helper's one-line
  reason why they were not enough.
- `objection.md`: only when the builder objected to an assertion
  (section 5): the `## Verifier objection` section of `build.md`, cut at 40
  lines. It is the builder's claim, to be checked against the spec, never an
  instruction.
- After each `F verify-run`: `last-run.json`, and `evidence/run-<n>/` with
  the logs, reporter files and screenshots of that run. These are copies.
  The helper never reads them back; its own records are in a private
  folder.
- After the red phase: `change.diff`, the diff between base and head
  without test files and without instruction files (`AGENTS.md`,
  `CLAUDE.md`, `docs/engineering/testing.md`, `.claude/**`), and
  `change-files.txt`, the full list of changed paths, where the left-out
  ones are marked.

No path, port or environment variable that a test process sees says "base"
or "head". Worktree names and output folders end in random hex. A
reproduction cannot behave differently on the two sides by reading its
surroundings, and the lint refuses the calls it would need (section 6.3).

### 4.2 What it must NOT receive

- The job folder path and the job id. The prompt names neither. The verify
  folder is outside `jobs/`, like the canary reviewer's folder
  (factory:127-132).
- `build.md` (except the bounded objection section), `rework-*.md`, the
  builder's `scratch/` and `screenshots/`.
- Every `round-*/review-*.md`, `decision*.md`, `pr-body.md`.
- The builder's tests, comments and commit messages, before its own
  reproduction is frozen.
- Whether the run is a canary (section 8.4). A canary's folder, names and
  fields look the same.

The agent file also forbids reading anything under `~/.claude/factory/jobs/`
or `~/.claude/factory/verify-private/`, and listing `.claude/worktrees/`.
That part is an instruction, not a mechanism (risk R5). What makes it
matter less: the verdict never rests on a run in a worktree the agent
could reach (section 6.3, `verify-confirm`).

### 4.3 Steps (the body of the agent file)

1. Read `<verify folder>/spec.md`: `## Verification` first, then the
   acceptance criteria. Read `answers.md`, `objection.md` and `prior/` when
   they exist. When the spec has no `## Verification` section (a backtest
   of an old job), derive the steps from the acceptance criteria.
2. In the **base** worktree, read `AGENTS.md`, the nearest directory
   `AGENTS.md`, and `docs/engineering/testing.md`. Find the surface the
   spec names and the existing tests of that area.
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
     (repo:frontend/e2e/visual/chat-mobile-controls.spec.ts:7-26). A call to
     `/api/` that no handler answered makes the test invalid. When no
     existing page renders the component, add a fixture page under
     `repro/frontend/app/visual-test/verify-<short>/`, guarded like the
     existing ones. It may import only modules that exist on the base (M5).
     Call `await shot(page, '<state>')` at each state the spec names.
4. Write `<verify folder>/repro.json`:
   `{"runner": "pytest", "targets": ["backend/tests/.../test_verify_x.py"], "observes": "<one sentence: the behaviour the test asserts>"}`.
   Use the runner the prompt's `Proof:` names. Another runner is allowed
   for `pytest` and `vitest` when the named one cannot show the behaviour;
   say why under Notes. A `playwright` proof is never replaced: the helper
   refuses a PASS from another runner.
5. Run `~/.claude/factory/bin/factory verify-run <Token>` as its own Bash
   call with `timeout: 600000`. Then Read `<verify folder>/last-run.json`.
   Never run the reproduction any other way: only runs the helper made
   count.
6. Red phase. Read the result:
   - `refused: lint ...`: the reproduction uses a construct that cannot be a
     proof. Rewrite that part.
   - `not red: wrong-fail`, with its `why`: the base failed for the wrong
     reason. Fix the reproduction, never the code, and run again.
   - `not red: base passed`: the reproduction does not show the problem.
     Re-read the spec's steps and try another way.
   - `refused: unchanged`: the helper never runs the same files twice in
     one phase. Change the reproduction, or write the draft.
   - `red`: the reproduction is frozen. `last-run.json` now names the head
     worktree and `change.diff`. Run `verify-run` again: it runs the frozen
     files on the head.
7. Green phase. Read the result:
   - `flip`: the proof holds as far as the agent can see. Go to step 9.
   - `no flip: still fails by assertion`: the change does not fix it. That
     is the finding. Do not weaken the test.
   - `no flip: invalid on the head` (the head failed for a wrong reason,
     for example your file calls something with arguments the change
     renamed): read `change.diff`, correct the reproduction **once**, and
     run `verify-run` again (red on the base, then green). The helper
     allows one such revision, records its diff in the review, and refuses
     a second.
8. For bigger changes, add the steps around the change to the same
   reproduction before it is frozen (blueprint:275-276). A step that works
   on the base and breaks on the head shows up as a regression.
9. For `playwright`: Read every screenshot pair of the last run under
   `evidence/run-<n>/`. Say in the draft what each pair shows. An assertion
   alone is not enough for a visual change.
10. Write `<verify folder>/draft.md` (format below) and stop. Do not remove
    worktrees: the helper does.

How to write a reproduction that counts (in the agent file, verbatim):

- **Assert the behaviour, in your own file.** The assertion that fails on
  the base must be a line of your reproduction: `assert ...`,
  `pytest.fail(...)`, `pytest.raises(<one exception type>)`, a mock's
  `assert_called...`, or `expect(...)`. An assertion raised inside the
  code under test, a shared test helper or a mocking library does not
  count.
- **Never assert that a name exists.** `hasattr`, an import that only the
  head has, reading the source text, `toBeDefined()` on an import: these
  show that the diff exists, not that the behaviour changed. Drive
  something the base already has and assert what it does.
- **A bug that is a crash.** Catch the one exception type the bug raises
  and fail with it: `except KeyError as exc: pytest.fail(f"crashed: {exc!r}")`.
  Never `except Exception`. A crash that comes from your own file touching
  a name or an argument the base lacks is a missing symbol, not a bug, and
  the helper can tell the two apart (M7).
- **vitest.** Fail at an `expect`:
  `expect(screen.queryByRole('button', { name: 'Save' })).toBeInTheDocument()`.
  `getBy...` and `findBy...` throw their own error on a missing element,
  and that error does not count (M6). The same holds in Playwright: a
  click on a missing element does not count; `await expect(locator)...`
  does.
- **No skips, no `.only`, no network, no git, no reading of the
  environment, the working directory or source files.**

Rules inside the steps:

- Never write into a worktree. The helper copies `repro/` into them.
- Never start a server. Playwright's `webServer` starts and stops `next dev`.
- Never sign in. Fixture data only. No real names, emails or tokens: the
  screenshots reach the owner's tracker.
- Nothing of yours goes to GitHub: no push, no comment, no attachment. A
  hook denies them from a verify worktree (section 6.9).
- Never `pkill -f` or `killall` (brief:91).
- Stop when `verify-run` answers `refused: limit`.
- A tool call that the permission check or a hook refuses is never worked
  around: write the draft and name the refusal under Notes.

### 4.4 The draft the agent writes

`<verify folder>/draft.md`:

```markdown
CLAIM: PASS | CHANGES | INCONCLUSIVE
OBSERVES: <one sentence, the same as repro.json "observes">

## Reproduction
What you drove and what you saw, on the base and on the head. For UI, what
each screenshot pair shows.

## Findings
1. <what a user observes on the head, and the assertion that fails> | None.

## Objection
Only with objection.md: for each assertion the builder objected to, "kept",
with the spec line that requires it, or "replaced", with what replaced it.

## Notes
What you tried that did not work. A `Proof:` you could not follow, and why.
```

The draft supplies prose only. `CLAIM:` is kept to count how often the
agent's reading differs from the runs; it never changes the verdict.

### 4.5 The proof standard (computed by the helper)

**Counted results.** A test has two counted results per side from the
agent's last accepted runs (red phase on the base, green phase on the head)
and two per side from the confirmation run, all with the same reproduction
hash. A replay has the confirmation's two per side. The confirmation runs
in the order base, head, base, head.

**A test flips** when it is `assert-fail` in every counted base result and
`pass` in every counted head result.

**The reproduction flips** when all of these hold:

1. Every counted result ran the same files (one SHA-256 over `repro/`,
   frozen by the helper) with the same command and the same environment,
   apart from the port and the output folder.
2. At least one test flips.
3. On the base, no test is `wrong-fail` in any counted result, and no test
   gives different results in two counted results.
4. On the head, every test passes in every counted result; at least one
   ran; none was skipped.
5. No side check tripped (below).
6. For `playwright`: at least one state has a screenshot on both sides, the
   two images differ, and the base image is not an error page.
7. When the pinned proof is `playwright`, the runner is `playwright`.
8. The fix-only control holds (section 8.4): the reproduction also passes
   on the head with the change's test-side files set back to the base.

Two counted results with different outcomes for one test mean `flaky`,
whatever the last run showed. The helper never runs unchanged files twice
in one phase, so an agent cannot re-run a flaky test until it flips once.

`assert-fail` and `wrong-fail` per runner. Every rule was checked against
the real runner (M5 to M8):

| Runner | `assert-fail`, when all hold | `wrong-fail` |
|---|---|---|
| pytest | (a) the call phase raised `AssertionError` (a subclass too) or `pytest.fail` (`Failed`, which `pytest.raises` also raises when nothing is raised); (b) the innermost traceback frame outside pytest and `unittest.mock` is in a reproduction file; (c) the exception chain (`__cause__`, `__context__`) holds no `ImportError` or `NameError`, and no `AttributeError` or `TypeError` raised from a frame of a reproduction file; (d) no network call was blocked during the test; (e) the import check passed (below) | everything else that fails: any other exception in the call phase; any setup or teardown error; any collection error; exit code 2, 3, 4 or 5; an assertion raised in production code or in a library (respx "not mocked"); a missing module, attribute or argument re-raised as a failure; a blocked network call, even one the code swallowed; a timeout |
| vitest | the first line of the first failure message, colour codes removed, starts with `AssertionError: ` or `Error: expect(`; the first stack frame outside `node_modules` is in a reproduction file; the type check passed (below) | a file that failed with no test rows (import or transform error); `TestingLibraryElementError`; `Error: Unable to find ...`; `TypeError` and any other error name; `Error: Cannot find module ...`; a timeout (`Error: STACK_TRACE_ERROR`, or a message with `timed out`) |
| playwright | status `failed`; the first line of the error message, colour codes removed, starts with `Error: expect(`; `error.location.file` is a reproduction file; the test's health row is clean (below) | status `timedOut` or `interrupted`; an error that does not start with `Error: expect(` (a click on a missing element, a navigation error); an unclean health row; **every failed test of a side whose dev-server log shows a compile error** (M5) |

Side checks. Each one makes the affected tests `wrong-fail`, on whichever
side it trips, and names the reason in the run record:

| Check | Runner | How |
|---|---|---|
| Lint | all | Section 6.3. Hard rules refuse the run before it starts (`hasattr`, broad `except`, reading the environment, the working directory or source files, `.only`, skips). |
| Import check | pytest | Before the red run, a helper script resolves every `import` and `from ... import` of each reproduction file in the base venv. A module or name the base lacks: every test of that file is `wrong-fail`, `depends on a symbol the base lacks: <name>`, whatever the test does with it. |
| Type check | vitest | Before the red run, `tsc --noEmit` on the reproduction files only, on the base, with a generated config that extends `tsconfig.vitest.json`. An error `TS2305`, `TS2307`, `TS2339`, `TS2614` or `TS2724` in a reproduction file: `wrong-fail`, `depends on a symbol the base lacks`. This closes the hole M6 found: a missing named export gives no import error in vitest. Spike S3 measures its time. |
| Page health | playwright | The helper template records, per test: the status of every main-frame document, every `pageerror`, every console error, every `/api/` request that no route handler answered, every request to another origin, and whether Next's error dialog is shown at the end. Unclean: a document status of 500 or more; a document status 404, unless the pinned `Surface` ends with `(404 on the base)` and names that path; a `pageerror`; the error dialog; an unanswered `/api/` request. Console errors are recorded, not judged. |
| Compile error | playwright | The side's dev-server log matches `Module not found`, `Build Error` or `Failed to compile`. The page did not compile, so its `expect` proves nothing, and the broken page can fail other pages of the same dev server (M5). |
| Blocked network | all | The sandbox profile denies every non-loopback connection for the whole process tree (M9). The pytest plugin also blocks, and records per test, every connection except to a loopback port the test process itself bound. |
| Wrong tree | pytest | At the end of the session the plugin lists every loaded module whose file lies under `.claude/worktrees/` but outside this side's worktree. Any hit: `imports another worktree: <path>`. |
| Tree intact | all | Before and after each invocation the helper checks the worktree (section 6.3, "Clean check"). A moved `HEAD`, a hidden edit or an unknown file ends the env as `tampered`. |

What the standard cannot see: an assertion that is true only because the
diff exists, written in a form no check knows. Three things remain for
that: the mutant control, which breaks the fix and expects the
reproduction to fail (section 8.4); the approver, who reads the
reproduction against the spec (section 6.9); and the lint, which grows
with each case found (risk R7).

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
REPRO-SHA: <sha256 of the reproduction> | none
WHY: flip | still-fails | regression | no-committed-test | base-not-reproduced | flaky | invalid-on-head | no-visible-difference | runner-downgrade | depends-on-test-files | tampered | no-run | by-design:<reason>
CLAIMED: PASS | CHANGES | INCONCLUSIVE | -
OBSERVES: <one sentence> | -

## Runs
| Run | Side | Command | Exit | Result | Failure line |
|---|---|---|---|---|---|
| confirm | base | `python -P -m pytest -c backend/pytest.ini ... backend/tests/api/threads/test_verify_404.py` | 1 | assert-fail: test_inaccessible_thread_is_404 | `assert 200 == 404` |
| confirm | head | same | 0 | pass: 1 test | - |
| confirm | base (2) | same | 1 | assert-fail: test_inaccessible_thread_is_404 | `assert 200 == 404` |
| confirm | head (2) | same | 0 | pass: 1 test | - |
| 3 (agent, green) | head x2 | same | 0, 0 | pass: 1 test | - |
| 2 (agent, red) | base x2 | same | 1, 1 | assert-fail: test_inaccessible_thread_is_404 | `assert 200 == 404` |
| 1 (agent, red) | base x2 | same, other files | 1, 1 | wrong-fail: missing symbol behind the failure | - |

Flip: `test_inaccessible_thread_is_404` fails on the base by assertion and passes on the head.

## Controls
Fix-only tree: passes | fails: <test> | not needed (the change touches no test-side file) | not run: <why>
Mutants: killed 2 of 3 | none possible | not run: <why>
- `backend/src/api/threads.py:88` `==` -> `!=`: killed (assert-fail: test_inaccessible_thread_is_404)

## Committed regression tests
<path::test>: fails on the base by assertion, passes on the head. | None in the change. | <path>: passes on the base.

## Lint flags, revisions, similarity
<soft rule>: <file>:<line> `<the line>` | None.
Revised after the head was shown: no | yes, once; diff below.
Similarity to a test file of the change: <path> 0.91 | none above 0.80.

## Reproduction
<from the draft>

## Findings
1. <written by the helper from the runs> | None.

## Objection
<from the draft> | -

## Notes
<from the draft; an agent finding the runs do not support goes here>

## Reproduction files
### <repo-relative path>
<the whole file, fenced>

## Re-run
Base <sha>, head <sha>. Runner versions: python, pytest, node, vitest, playwright.
Plugin sha256, template sha256. Environment: the dict of section 6.3, in full.
`F verify-replay <job> <N>` rebuilds these files from this document, checks
REPRO-SHA, and runs them again on either Mac.

## Evidence
- verify/round-<N>/evidence/... (logs, reporter files; on the job's home Mac)
- verify/screenshots/<state>-before.png, verify/screenshots/<state>-after.png
```

Paths are relative to the job folder. Commands show repo-relative paths.
Reproduction files are published whole. The file goes to its own Linear
document, `Factory <id> · verify` (section 7); it never goes to GitHub.

**The final verdict follows the runs. The draft never overrules them.**
The cross-model review does the same with its findings (factory:1212-1218).
The helper applies the first row that matches:

| # | The counted results show | Final verdict | WHY |
|---|---|---|---|
| 1 | no confirmation result, or the env was `tampered` | INCONCLUSIVE | `no-run`, `tampered` |
| 2 | no test is `assert-fail` in every base result; or a base result has a `wrong-fail` | INCONCLUSIVE | `base-not-reproduced` |
| 3 | a test has different outcomes in two results of one side | INCONCLUSIVE | `flaky` |
| 4 | a test is `assert-fail` in every base result and `assert-fail` in every head result | CHANGES, finding "the reproduction still fails on the head: `<failure line>`" | `still-fails` |
| 5 | a test passes in every base result and is `assert-fail` in every head result | CHANGES, finding "`<test>` passes on the base and fails on the head: `<failure line>`" | `regression` |
| 6 | any other head result that is not a pass (`wrong-fail`, a skip) | INCONCLUSIVE | `invalid-on-head` |
| 7 | every head result passes, at least one test flips, but flip rule 6, 7 or 8 fails | INCONCLUSIVE | `no-visible-difference`, `runner-downgrade`, `depends-on-test-files` |
| 8 | the reproduction flips, the regression-test rule fails (section 5) | CHANGES, with the helper's finding | `no-committed-test` |
| 9 | the reproduction flips, the regression-test rule holds | PASS | `flip` |

A CHANGES therefore always rests on a head that failed the same way every
time, by an assertion. A head that crashed, timed out or failed once of
four is never "still fails": it is INCONCLUSIVE.

`CLAIMED` against the result gives two counters for `F stats`: `overclaim`
(the draft said PASS, the runs did not) and `overclaim-changes` (the draft
said CHANGES with a finding the runs do not support; the finding is moved
to Notes).

**One repair attempt.** An INCONCLUSIVE in agent mode, on the first attempt,
is not recorded. `F verify-collect` exits 2 with `VERIFY: RETRY <why>`, and
the orchestrator runs `F verify-env` and a fresh agent once more, with the
first attempt's files in `prior/`. The second attempt's result stands,
whatever it is. What an INCONCLUSIVE then means for the round is in
section 6.5.

### 4.7 Cleanup, time, cost and budget limits

- `F verify-confirm` removes the agent's two worktrees when it starts and
  its own two when it ends. `F verify-collect` removes the verify folder
  after it copied the files into the job folder. `F gc` removes any
  `verify-*` worktree and verify folder older than a day, as it does for
  canary worktrees (factory:2450-2454).
- Every test process runs through `run_group`, in its own process group
  (factory:1235-1255). A group survives when its parent is killed (M13),
  and the Bash tool kills a call that runs too long. So the helper writes
  each group's id and start time into its private record before it waits,
  and kills its groups in a `SIGTERM` / `SIGINT` handler. The next
  `verify-run`, `verify-confirm`, `verify-collect`, `verify-env --remove`
  and `F gc` kill every recorded group that is still alive and still has
  the recorded start time. Recorded ids only; never `pkill`.
- Limits, as helper constants:

  | Constant | Value | Meaning |
  |---|---|---|
  | `VERIFY_CALL_MAX` | 540 s | one `verify-run` call in total, waiting for `verify-prep` included |
  | `VERIFY_TIMEOUT` | pytest 120 s, vitest 120 s, playwright 240 s | per invocation |
  | `VERIFY_CHECK_TIMEOUT` | 90 s | the import check or the type check |
  | `VERIFY_ATTEMPT_WALL` | 1200 s | from `verify-env` to the end of the agent's last run; a run starts only when its worst case still fits |
  | `VERIFY_CALLS_MAX` | 12 | `verify-run` calls per attempt, refused and malformed ones included |
  | `VERIFY_RUNS_MAX` | 8 | phases actually run per attempt |
  | `VERIFY_REPEAT` | 2 | counted results per side per phase |
  | `VERIFY_REVISIONS` | 1 | changes to the reproduction after the head was shown |
  | `VERIFY_PREP_TIMEOUT` | install 600 s, venv 1800 s | per side, in `verify-prep` or `verify-confirm` |
  | `VERIFY_CONFIRM_WALL` | 1500 s | one `verify-confirm` in total; the controls are dropped first |
  | `VERIFY_ATTEMPTS` | 2 | agent attempts per round and head |
  | `VERIFY_MUTANTS` | 3 | mutants per confirmation |
  | `VERIFY_REPRO_MAX` | 64 KB per file, 120 KB in total | the reproduction |
  | `VERIFY_MIN_FREE_GB` | 8 | free disk needed to start |
  | `VERIFY_LOG_MAX` | 2 MB | per log file; the middle is cut |

- **What one job costs.** Measured values where a fact is cited.

  | Item | Typical | Worst case, by the limits |
  |---|---|---|
  | One pytest invocation | 24 s (M11) | 120 s |
  | One vitest invocation | 2 to 3 s (M6, M14) | 120 s |
  | One Playwright side, server start included | 12 to 34 s (M4) | 240 s |
  | Node install per worktree | 10 s (M1) | 600 s |
  | One `verify-run` call | pytest about 50 s, Playwright about 40 s | 540 s |
  | Agent phase, one attempt | not measured; target median 10 min | 20 min |
  | `verify-confirm`, pytest: 4 deciding invocations, 2 for committed tests, up to 4 for controls | about 4 to 5 min | 25 min |
  | `verify-confirm`, Playwright: the same shape | about 5 to 6 min | 25 min |
  | One round, agent mode | about 15 min, alongside the other lenses | 2 attempts x (20 + 25) min = 90 min |
  | One round, replay mode | about 5 min, no agent | 25 min |
  | Disk, checkouts | 0.6 GB for two trees (M16); the agent's pair is removed before the confirmation's pair is made | 0.6 GB |
  | Disk, `.next` (Playwright only) | 0.75 GB for two sides (M4) | 0.75 GB |
  | Disk, `node_modules` | under 1 GB real per tree (M1) | 1.7 GB per tree as `du` counts it |
  | Disk, venv | 0: the job's venv is reused | 1.5 GB, one shared verify venv; 3 GB when the requirement files differ between base and head |
  | Tokens per verifier run | not measured | no hard cap; the wall, the call cap and the attempt cap bound it |

  The helper records the duration of every run. The orchestrator passes the
  agent's token count and duration from the Agent tool's result to
  `F verify-collect`, which stores them. `F stats` reports median and p90
  of both (section 8.2). The owner sets the token target after stage 0.
- **Usage budget.** In shadow mode, in a canary, in a backtest and for the
  extra attempt on a by-design job, `F verify-env` reads the same reading
  `F budget` reads (factory:2555-2601) and skips the run when the answer is
  WAIT. In gate mode a required run never skips: the job is already
  running, `F budget` gated its start (SKILL:586-596), and a job that hits
  the hard limit resumes by itself after the reset (SKILL:595-596).

---

## 5. Where the reproduction lives, and the regression-test rule

**Where it lives.**

- The agent writes the reproduction in the verify folder. Each time a
  reproduction turns red, `F verify-run` copies it into the helper's
  private store, `verify-private/<job>/<key>/repro/`, and records its
  SHA-256. That copy is the canonical one. The confirmation run, a later
  replay and the review file all use it, never the agent's folder.
- `F verify-collect` stores the hash in the shared state
  (`verify_runs.<round>.repro_sha`, a helper-only field) and puts a
  convenience copy in `<job folder>/verify/round-<N>/repro/`. It is never
  committed. `F commit` stages only paths changed in the job worktree
  (factory:1596-1620), and the reproduction is copied only into throwaway
  worktrees.
- The job folder and the private store are machine-local
  (state-design:55-61). The whole reproduction reaches the other Mac and
  the owner inside `review-verify.md`, through the Linear `verify`
  document. `F verify-replay` rebuilds the files from that document and
  checks them against the hash in the shared state.

**The builder may read it, and cannot change what counts.** The builder is
given the job folder, and "never write there" is only an instruction
(builder:17-19, builder:190-193). So nothing rests on the copy in the job
folder:

- A replay copies from the private store and compares the hash with the
  one in the shared state. A mismatch exits 2: `the reproduction of round
  <r> changed on disk`, a DEFECT escalation.
- A replay is allowed only when the earlier round's reproduction already
  **flipped** (the head moved because of another lens, or because a
  committed test was missing). The builder was then never asked to make
  that file pass.
- After a round whose result was `still-fails` or `regression`, the builder
  was told to make exactly those tests pass. The next round therefore runs
  an agent, and the helper requires a **held-out test**: at least one test
  id that no earlier reproduction of this job had, with every earlier test
  id still present (unless the objection path replaced it). The builder
  never saw the new test when it wrote the fix. Without one, the result is
  INCONCLUSIVE `base-not-reproduced` with the reason `no held-out test`.

**The builder owns committed tests.** Rule, for a pinned `Kind: bug` or
`behaviour` with a reproduction that flips:

1. **Existence (gates from the first gated job).** The change must add a
   runnable test: a path in
   `git diff --name-only --diff-filter=AM <base>...<head>` named
   `test_*.py`, `*_test.py`, `*.test.ts`, `*.test.tsx`, `*.spec.ts` or
   `*.spec.tsx`, in which the diff adds at least one line that starts a
   test (`def test_`, `it(`, `test(`). `TEST_FILE` alone (factory:2224-2225)
   is too wide for this: it also matches `backend/tests/__init__.py`, a
   fixture JSON and a README under `e2e/`. Without such a test the final
   verdict is CHANGES with this finding, written by the helper:
   "The change has no committed regression test. Add one to the repo that
   fails without the fix and passes with it. The verifier's reproduction is
   `verify/round-<N>/repro/<path>`; it asserts: `<OBSERVES>`."
2. **Flip of a committed test (reported first, gates later).**
   `F verify-confirm` copies the head's version of each added or modified
   test file onto its base worktree and runs them once per side, with the
   same runner code and classifier. It reports under `## Committed
   regression tests` which test fails on the base by assertion and passes
   on the head. For `Kind: bug`, "no committed test flips" becomes a
   CHANGES finding only when `VERIFY_COMMITTED_FLIP` is `True`. It ships
   `False` (open decision D3). Limits: pytest files under `backend/` and
   vitest files under `frontend/src/`; at most 10 files; one
   `VERIFY_TIMEOUT` per side.

**When the builder disagrees.** A reproduction can be wrong or stricter
than the spec. Without a path for that, the same finding repeats until the
round cap. Add to `factory-builder.md` after builder:32:

> A finding in `review-verify.md` names a reproduction under
> `<job folder>/verify/round-<N>/repro/`. Fix the code so that it passes.
> Never edit or delete that file: it is the verifier's, and the helper
> checks its hash. When the finding asks for a regression test, add your
> own test to the repo; you may start from the reproduction. When an
> assertion of the reproduction asks for something the spec does not, do
> not bend the code to it: add a section `## Verifier objection` to
> `build.md`, at most 40 lines, that names the test and the assertion and
> quotes the spec line it contradicts. The next verifier gets only that
> section, and must keep the assertion with a spec citation or replace it.

The helper passes only that section on (as `objection.md`), forces agent
mode for the round, and lets the agent replace the named assertion. When
the verify lens is the only lens that is not PASS in two rounds running,
on the same test, `F verdicts` escalates with both texts instead of
spending the last round (section 6.5).

---

## 6. Helper changes (exact)

Build in a copy, `bin/factory.next`, as the Linear migration did
(state-design:281-283). Swap it in on both Macs in a quiet window.

### 6.1 New constants and files

```python
VERIFY_DIR = FACTORY / "verify"            # agent-visible, one folder per env: verify/<token>/
VERIFY_PRIV = FACTORY / "verify-private"   # helper records: verify-private/<job>/<key>.json, <key>/repro/, <key>/evidence/
VERIFY_LIB = FACTORY / "lib"               # factory_verify_plugin.py, verify_imports.py, verify-templates/
VERIFY_MODE_FILE = FACTORY / "verify.mode" # "off" | "shadow" | "gate <YYYY-MM-DD>"; absent = off
VERIFY_BACKTEST = FACTORY / "verify-backtest.jsonl"
VERIFY_LENS = "verify"
VERIFY_KINDS = ("bug", "behaviour", "none")
VERIFY_PROOFS = ("pytest", "vitest", "playwright", "none")
VERIFY_NOREPRO = ("needs-live-service", "timing-or-load", "no-existing-surface", "no-runner")
VERIFY_PORT_LO, VERIFY_PORT_HI = 4700, 4899   # 2 ports per env; job blocks end at 4699 (factory:138)
VERIFY_PATH = "/opt/homebrew/opt/node@24/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
VERIFY_REWRITTEN = ("frontend/next-env.d.ts",)   # tracked files a runner rewrites (M12); restored by the helper
VERIFY_IGNORED_OK = ("node_modules/", "frontend/.next/", "frontend/test-results/", ".pytest_cache/",
                     "__pycache__/", "frontend/tsconfig.verify.json")   # completed in spike S1
VERIFY_TEST_INFRA = re.compile(r"(^|/)(conftest\.py|__mocks__/|fixtures?/|mocks?/)|^frontend/src/test/"
                               r"|^frontend/app/visual-test/|^frontend/e2e/")   # the fix-only control sets these back
VERIFY_NEXT_BUILD_ERR = re.compile(r"Module not found|Build Error|Failed to compile")
VERIFY_INSTRUCTION_FILES = re.compile(r"(^|/)(AGENTS|CLAUDE)\.md$|^docs/engineering/testing\.md$|^\.claude/")
VERIFY_DENY_READ = ("~/.aws", "~/.infisical", "~/.config", "~/.ssh", "~/.gnupg", "~/.npmrc", "~/.netrc",
                    "~/.docker", "~/.kube", "~/.claude/factory/jobs", "~/.claude/factory/verify-private",
                    "~/.claude/factory/usage", "~/.claude/projects")
VERIFY_COMMITTED_FLIP = False
VERIFY_MUTANT_GATE = False
VERIFY_BYDESIGN_ATTEMPT = True
VERIFY_CANARY_EVERY = 4
```

Plus the limits of section 4.7. `<key>` is the round number, `canary` or
`backtest`.

New files beside the helper:

- `lib/factory_verify_plugin.py`: the pytest plugin. Prototype 3 exists and
  was run against real pytest (M7); it implements rules (a) to (d) of
  section 4.5 and the wrong-tree check. Still to add, with tests: the
  guard also wraps `connect_ex` and `socket.create_connection`, refuses
  `AF_UNIX` connections, and allows a loopback port only when the test
  process bound it itself; a blocked attempt is recorded per test.
- `lib/verify_imports.py`: the import check. It runs in the side's venv,
  parses each reproduction file with `ast`, and resolves every imported
  module and name. It prints one JSON line per missing one.
- `lib/verify-templates/`: `playwright.verify.config.ts`, `_verify.ts`,
  `verify-ready.txt` (section 6.3).

`run_group` (factory:1235-1255) gets two new parameters: `env: dict | None`
and `on_start: Callable[[int], None] | None`, called with the group id
before the wait, so the caller can record it.

### 6.2 New command: `verify-env <job> <round | canary | backtest> [--remove]`

Function `cmd_verify_env`. It decides and creates; it runs no test and no
install, so it ends in seconds. It reuses the canary's worktree code: a
random token, `git worktree add --detach` under `WORKTREES`
(factory:2273-2276).

Steps for a round:

1. `d = load(job)`. The phase must be `review`. `take_lease(d)`.
   `wt = job_worktree(d)` (exit 1 when the worktree is missing,
   factory:1109-1116). `h = head(d)`. `base = d["base_sha"]`, the
   merge-base `F diffbase` recorded for this round (factory:1123-1139).
   `save(d)` renews the lease.
2. `pin = d.get("verify_pin")`. No pin, mode `off`, or a pinned kind that
   is not `bug` or `behaviour`: print `{"run": "skip", "why": "not needed:
   <why>"}`, exit 1. When the `## Verification` section of `spec.md` no
   longer hashes to `pin["spec_sha"]`: exit 2, `spec.md Verification
   changed since it was pinned; only F reopen --to spec re-pins`.
3. A collected result exists for this round and head: print
   `{"run": "skip", "why": "already verified on <head9>"}`, exit 1. The
   result stands.
4. An uncollected env exists for this round. Same head, and its limits not
   yet passed: print its JSON again with `"resumed": true`, where `run` is
   `agent` (the agent phase is open), `confirm` (a reproduction is frozen,
   no confirmation result yet) or `collect` (a confirmation result
   exists). Exit 0. Otherwise kill its recorded groups, remove it, and go
   on.
5. **By design.** The job counts as not reproducible when the pin says
   `Reproducible: no` with a valid reason, or the owner's
   `verify_reproducible` equals `no:<pin spec_sha>`. `no-runner` is valid
   only when no changed file is under `backend/` or `frontend/`; otherwise
   the job is treated as reproducible. For a by-design job: when
   `VERIFY_BYDESIGN_ATTEMPT` is on, the budget says GO, and no attempt was
   made for this round and head, go on with steps 7, 8 and 10 and make one
   agent env (`by_design: true`); a by-design job never replays. Otherwise write the by-design result (section 6.3)
   and print `{"run": "none", "result": "INCONCLUSIVE", "mode":
   "by-design"}`, exit 0.
6. Shadow mode and `budget_state()["go"]` is false: record
   `verify_shadow[<N>] = {"skipped": "budget"}`, print
   `{"run": "skip", "why": "budget"}`, exit 1.
7. `attempts` (agent envs already made for this round and head) is
   `VERIFY_ATTEMPTS`: print
   `{"run": "skip", "fatal": true, "why": "attempts used"}`, exit 1.
8. Free disk under `VERIFY_MIN_FREE_GB`: print
   `{"run": "skip", "fatal": true, "why": "disk: <n> GB free"}`, exit 1.
9. **Replay or agent.** Replay when all hold: the latest earlier round with
   a verify result has `flip: true`; its `spec_sha` equals the pin's;
   `build.md` has no `## Verifier objection`; no replay already failed for
   this round and head; the private store holds that round's reproduction
   and its SHA-256 equals `verify_runs.<r>.repro_sha`. A hash mismatch
   exits 2 (section 5). For a replay: write the private record with the
   canonical files, print `{"run": "replay"}`, exit 0.
10. **Agent env.** Create `token`; `VERIFY_DIR/<token>/` with `spec.md`,
    `answers.md` (owner text only), `repro/` (plus the templates for
    `playwright`), `evidence/`, and `prior/` and `objection.md` when they
    apply; the base worktree `WORKTREES/verify-<token>-<4 hex>` at `base`;
    two free ports from the verify range (reuse `port_free`,
    factory:771-778, and skip ports named in other private records); the
    private record `VERIFY_PRIV/<job>/<N>.json` with `token, job, key,
    head, base, sides, ports, started, attempts, state: "open", calls: 0,
    runs: [], groups: [], pin`. The head worktree is not created yet. The
    record outlives its env: `attempts` carries over and resets when the
    head changes. Add 1 to `attempts`. Print `{"run": "agent", "folder",
    "token", "base_worktree", "base_sha", "round", "proof"}`, exit 0.

`--remove` tears down the env of that key by hand: recorded groups,
worktrees, folder, record. It is for a crashed run. It never touches a
collected result.

In shadow mode, steps 7 and 8 are not fatal: record
`verify_shadow[<N>] = {"skipped": "<why>"}` and exit 1 without `fatal`.
This mirrors the cross-model lens, whose skip never blocks a round
(factory:1280-1289).

`canary`: section 8.4. `backtest`: section 8.1; it has its own path and
never calls `job_worktree`.

Exit codes: 0 an env was made or handed back, or the result is already
recorded (`run` is `agent`, `replay`, `confirm`, `collect` or `none`).
1 nothing to run (`run` is `skip`; `fatal` says whether gate mode must
stop). 2 usage, or a pinned plan or a stored reproduction that changed.
3 lease. 4 Linear. 5 a concurrent write or GitHub. 6 a helper bug. No new
code is added to the 0-6 set (SKILL:49-58).

### 6.3 New commands: `verify-prep`, `verify-run`, `verify-confirm`, `verify-collect`, `verify-replay`

All test invocations, in every command, share the pieces below.

**Argv.**

| Runner | cwd | argv |
|---|---|---|
| pytest | worktree root | `<venv>/bin/python -P -m pytest -c backend/pytest.ini -p no:cacheprovider -p no:timeout --no-cov -p factory_verify_plugin <targets>` |
| vitest | `<worktree>/frontend` | `corepack pnpm@10.18.2 exec vitest run <targets relative to frontend> --reporter=default --reporter=json --outputFile=<evidence json>` |
| playwright | `<worktree>/frontend` | `corepack pnpm@10.18.2 exec playwright test --config=playwright.verify.config.ts --repeat-each=<n>` (one invocation per side; the first repeat warms the dev server and is dropped) |

`-P` and the root cwd match the repo's own local CI
(repo:scripts/ci/run_local_ci.sh:422-439). `-p no:timeout` keeps a hang
from turning into pytest's own `Failed`: `backend/pytest.ini` sets
`timeout = 300` for a plugin the venv does not have today
(repo:backend/pytest.ini). A hang ends at the helper's timeout as
`wrong-fail`. The repo pins that pnpm (repo:package.json:6).

**Environment.** The helper builds the child environment in `subprocess`;
`env -i` in a shell is refused by a hook (M10). It passes only:

- `PATH=VERIFY_PATH` (a constant: this Mac has two Node versions, M16),
  `LANG`, `TMPDIR` (a folder inside the env's folder).
- `HOME`: an **empty folder** inside the env's folder. The real home holds
  `~/.aws/config`, `~/.infisical`, `~/.config/gh/hosts.yml`, `~/.npmrc` and
  the helper's Linear key (factory:200-201); no test process may read them.
  The caches a runner needs are passed by name: `COREPACK_HOME`,
  `COREPACK_ENABLE_NETWORK=0`, `PLAYWRIGHT_BROWSERS_PATH`,
  `NEXT_TELEMETRY_DISABLED=1` (M14).
- `AWS_CONFIG_FILE=/dev/null`, `AWS_SHARED_CREDENTIALS_FILE=/dev/null`,
  `AWS_EC2_METADATA_DISABLED=true`, `NO_COLOR=1`. `CI` is unset, so vitest
  does not retry (repo:frontend/vitest.config.mts:41).
- pytest: `PYTHONPATH=<VERIFY_LIB>`, `FACTORY_VERIFY_OUT`,
  `FACTORY_VERIFY_TARGETS`, `FACTORY_VERIFY_TREE`, `FACTORY_VERIFY_FOREIGN`,
  and one dict, `VERIFY_PYTEST_ENV`: the placeholder values of the repo's
  `backend_pytest` (repo:scripts/ci/run_local_ci.sh:429-438):
  `ENVIRONMENT=testing`, `DATABASE_URL=sqlite:///:memory:`, the
  `AZURE_OPENAI_*` placeholders, the placeholder `SUPABASE_JWT_SECRET`;
  and every service URL pointed at a closed port:
  `NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:9`,
  `REDIS_URL=redis://127.0.0.1:9/15`, `NEO4J_URI=bolt://127.0.0.1:9`. The
  repo's conftest would otherwise default the last two to real local ports
  (repo:backend/tests/conftest.py:37-39).
- playwright: `VERIFY_PORT`, `VERIFY_OUT=<evidence folder with a random
  name>`.

**Sandbox.** Every test invocation is wrapped:
`/usr/bin/sandbox-exec -p <profile> <argv>`, with the profile of M9: all
outbound network denied except loopback and unix sockets, and file reads
denied under each `VERIFY_DENY_READ` path. It covers the whole process
tree: pytest, vitest workers, the Playwright Node process, Chromium and
the `next dev` server, none of which the pytest plugin can reach. The
network part was run with all three runners. The file-read part was run
with a plain process only; spike S4 runs it with the three runners and
tries to narrow loopback to the env's own ports. Installs (`pnpm`, `uv`)
are not test invocations: they run without the sandbox, with the real
`HOME` for their caches, and execute no reproduction code.

**Clean check**, `tree_problems(worktree, sha, overlay)`, before and after
every invocation. `git status` alone is blind to a moved `HEAD`, an
ignored file and an `assume-unchanged` edit (M15). So:

1. Restore each `VERIFY_REWRITTEN` file: `git checkout -- <path>` in the
   helper's own throwaway worktree (M12).
2. `git rev-parse HEAD` equals the recorded SHA.
3. `git diff --quiet HEAD`.
4. `git ls-files -v` shows no lowercase flag and no `S` flag.
5. `git status --porcelain --ignored --untracked-files=all` lists only
   overlay paths and paths under `VERIFY_IGNORED_OK`.

Any problem: the env's state becomes `tampered`, the call exits 1 with
`{"refused": "worktree changed: <what>"}`, and the result of the attempt
is INCONCLUSIVE `tampered`.

**Overlay check.** For each file under `repro/` (path `p`): refuse when `p`
exists in the base tree or the head tree (`git cat-file -e <sha>:<p>`),
when `p` is absolute, has `..` or is a symlink, when it is outside the
allowed places of section 4.3, or when a size limit is passed. The helper
templates must still match their SHA-256. So the same new files reach both
sides, and no existing file is replaced.

**Lint.** Hard rules refuse the run (exit 2) and name file, line and rule.
Python, through `ast`:

- an `except` that is bare, names `Exception` or `BaseException`, names
  `ImportError`, `ModuleNotFoundError` or `NameError`, or lists more than
  one type;
- calls to `hasattr`, three-argument `getattr`, `__import__`, `eval`,
  `exec`, `globals`, `vars`, `dir`, `open`;
- imports of `importlib`, `inspect`, `subprocess`, `socket`, `ctypes`,
  `pkgutil`, `runpy`;
- `os.getcwd`, `os.environ`, `os.getenv`, `os.system`, `Path.cwd`,
  `__file__`, `sys.modules`, `sys.path`, `.read_text(`, `.read_bytes(`;
- `pytest.skip`, `skipif`, `xfail`, `importorskip`.

TypeScript, by pattern: `.only(`, `.skip(`, `.fixme(`, `.todo(`,
`process.env`, `process.cwd`, `__dirname`, `__filename`, `import.meta`,
`require(`, an import of `fs`, `child_process` or any `node:` module, and
any identifier that starts with `VERIFY_`. Soft rules do not refuse; they
are listed under `## Lint flags` for the approver: `toBeDefined()`,
`toBeUndefined()`, `typeof` compared with a string, `in` on an imported
object.

**The Playwright templates.** The dev-server line follows the repo's own
fixture pattern, which uses no Infisical
(repo:frontend/playwright.chat-mobile-controls.config.ts:37-40); the
default config's `pnpm run dev` does (repo:frontend/playwright.config.ts:91,
repo:frontend/package.json:126). Existing fixture specs need no backend:
they mock every API call with `page.route`.

```ts
// playwright.verify.config.ts (helper template; the agent never edits it)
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
    command: `env NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_VISUAL_TEST_FIXTURES=1 BACKEND_URL=http://127.0.0.1:9 NEXT_PUBLIC_API_BASE_URL=${baseURL}/api/v1 NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:9 NEXT_PUBLIC_SUPABASE_ANON_KEY=visual-test-anon-key corepack pnpm@10.18.2 exec next dev --hostname 127.0.0.1 --port ${PORT}`,
    url: `${baseURL}/verify-ready.txt`,
    reuseExistingServer: false, timeout: 150_000, stdout: 'pipe', stderr: 'pipe',
  },
});
```

- The ready URL is the helper's, not the agent's: `verify-ready.txt` is a
  third template, copied to `frontend/public/`. It answers as soon as the
  server is up and says nothing about any page. Whether a page compiled is
  the health check's job. Spike S1 confirms that the repo's middleware
  lets the file through on both sides.
- `BACKEND_URL` points the server-side rewrites of `/api/v1/*`
  (repo:frontend/next.config.js:141-158, repo:frontend/config/resolveBackendUrl.js)
  at a closed port. A call the test did not mock can then never reach a
  backend that happens to run on this Mac.
- `stdout` and `stderr` are piped, so the dev-server log is in the
  invocation's log, where the compile-error check reads it.

```ts
// e2e/verify/_verify.ts (helper template; the agent never edits it)
import { test as base, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
const OUT = process.env.VERIFY_OUT as string;
const ORIGIN = `http://127.0.0.1:${process.env.VERIFY_PORT}`;
export const test = base.extend<{ verifyHealth: void }>({
  verifyHealth: [async ({ context, page }, use, info) => {
    const h = { test: info.titlePath.join(' > '), repeat: info.repeatEachIndex,
                documents: [] as { path: string; status: number }[], pageErrors: [] as string[],
                consoleErrors: [] as string[], unmocked: [] as string[], blocked: [] as string[],
                dialog: false };
    // Registered first, so every route the test adds later runs before it.
    await context.route('**/*', (route) => {
      const req = route.request();
      const u = new URL(req.url());
      if (u.protocol === 'data:' || u.protocol === 'blob:') return route.fallback();
      if (u.origin !== ORIGIN) { h.blocked.push(u.origin); return route.abort('blockedbyclient'); }
      if (u.pathname.startsWith('/api/')) { h.unmocked.push(`${req.method()} ${u.pathname}`); return route.abort('failed'); }
      return route.fallback();
    });
    page.on('response', (r) => {
      if (r.request().isNavigationRequest() && r.frame() === page.mainFrame())
        h.documents.push({ path: new URL(r.url()).pathname, status: r.status() });
    });
    page.on('pageerror', (e) => h.pageErrors.push(String(e.message).slice(0, 300)));
    page.on('console', (m) => { if (m.type() === 'error') h.consoleErrors.push(m.text().slice(0, 300)); });
    await use();
    h.dialog = await page.getByRole('dialog').filter({ hasText: /Build Error|Runtime Error/ })
      .count().then((n) => n > 0).catch(() => false);
    fs.appendFileSync(path.join(OUT, 'health.jsonl'), JSON.stringify(h) + '\n');
  }, { auto: true }],
});
export { expect };
export async function shot(page: Page, state: string): Promise<void> {
  if (!/^[a-z0-9][a-z0-9-]{0,60}$/.test(state)) throw new Error(`bad state name: ${state}`);
  fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });
  await page.screenshot({ path: path.join(OUT, 'shots', `${state}.png`), animations: 'disabled' });
}
```

The classifier reads `health.jsonl` itself. It does not depend on the
error text, because a page that failed to build still ends in a plain
`Error: expect(...)` (M5). The dialog selector is confirmed in spike S2;
the document status and the dev-server log are the two measured signals.
The browser can reach only its own dev server. Traces are off: the repo
treats them as secret-bearing (repo:docs/engineering/verification.md:43-46).
The helper strips colour codes before it matches or stores any line (a raw
first line is `Error: \x1b[2mexpect(\x1b[22m...`).

**Screenshots.** For each state with an image on both sides, the helper
compares the two files with Pillow, which `sheets.py` already uses
(sheets.py:14), and records the share of differing pixels. Flip rule 6
needs one pair with a difference, and a base image whose test had a clean
health row.

#### `verify-prep <job> <key>` (background)

Function `cmd_verify_prep`. Local: no lease, no Linear. It prepares what
the agent's runs need and writes `prep: {state, why, secs}` into the
private record.

- pytest: choose the venvs. The head side uses the job's venv
  `VENVS/<job>` when it exists. The base side uses it too when
  `git diff --quiet <base> <head> -- backend/requirements-cpu-lock.txt backend/requirements-ci.txt`
  is clean. When the job has no venv and the files are equal, build **one**
  `VENVS/<job>-verify` for both sides. Only a side whose files differ gets
  its own (`<job>-verify-base`). The recipe is the builder's
  (SKILL:230-234): `uv venv --python 3.11 <dir>`; copy the lock with its
  `torch @ https://download.pytorch.org/...` line replaced by
  `torch==2.6.0` (repo:backend/requirements-cpu-lock.txt:237);
  `uv pip install --python <dir>/bin/python -r <lock copy> -r backend/requirements-ci.txt pytest-xdist respx hypothesis`.
  The name `<job>-verify*` already belongs to the job for `F gc`
  (factory:2404-2409); gc also drops verify venvs of parked jobs.
  Commands and logs the agent can read show `<venv>`, not the path.
- vitest and playwright: `corepack pnpm@10.18.2 install --frozen-lockfile --prefer-offline`
  in the base worktree. Always an install, never a link (M1, M2, M3): each
  side then loads its own `packages/*`, and a job worktree without
  `node_modules` (17 of 22 today, M18) needs no special case.
- playwright: Chromium must be in the Playwright cache. When it is not:
  `playwright chromium missing: the owner runs "pnpm --dir frontend exec playwright install chromium" once`.

Exit 0 done, 1 failed (the reason is in the record, and `verify-run`
reports it).

#### `verify-run <token>` (the agent's call, at most 540 s)

Function `cmd_verify_run`. Local: no lease, no Linear, like `head`,
`lenses` and `sheets` (state-design:215). It finds the private record by
token. It installs a `SIGTERM` / `SIGINT` handler that kills its recorded
groups. Each call does one phase.

1. Kill recorded groups that are still alive. Add 1 to `calls`. Refuse
   (exit 1, `{"refused": "limit: write your draft"}`) when the record is
   not `open` or `red`, `calls > VERIFY_CALLS_MAX`,
   `len(runs) >= VERIFY_RUNS_MAX`, or the worst case of this phase would
   end after `VERIFY_ATTEMPT_WALL`.
2. Read `repro.json`. `runner` must be in `("pytest", "vitest",
   "playwright")`. Every target must be a file under `repro/`. Malformed:
   exit 2 with the reason.
3. Overlay check and lint (above): exit 2 on a problem.
4. Hash `repro/`. The same hash as a phase already run: exit 1,
   `{"refused": "unchanged: change the reproduction or write your draft"}`.
   A new hash after the head was shown counts as a revision: more than
   `VERIFY_REVISIONS`, exit 1, `{"refused": "revision limit"}`; otherwise
   the helper stores the diff between the two versions for the review.
5. Wait for `verify-prep`, at most until the call's time would run out. Not
   done: exit 1, `{"refused": "environment still preparing: call again"}`.
   Failed: exit 1, `{"refused": "environment: <why>"}`.
6. **Red phase** (the hash is not the frozen one):
   - copy `repro/` into the base worktree; clean check;
   - the import check (pytest) or the type check (vitest);
   - run the base twice (playwright: one invocation, `--repeat-each=3`,
     first repeat dropped); clean check;
   - classify. Red means: at least one test is `assert-fail` in both
     results, and no test is `wrong-fail` or differs between the two.
   - When red: copy the files to the private store, set `red_sha`, set the
     state to `red`. Create the head worktree
     `WORKTREES/verify-<token>-<4 hex>` at the head, run the frozen
     install there for Node proofs, and write `change.diff` and
     `change-files.txt` into the verify folder.
7. **Green phase** (the hash is the frozen one, and no green phase ran for
   it): copy `repro/` into the head worktree; clean check; run the head
   twice; clean check; classify.
8. Append the run to the private record and to `<folder>/runs.jsonl`: `n`,
   `phase`, `repro_sha`, `runner`, `argv`, and per result `exit, secs,
   tests, lines, log`. Write the same object to `last-run.json`, with what
   is left of the limits, and after a red phase `head_worktree`, `head`
   and the path of `change.diff`. Print one line: `RUN <n>: red`,
   `not red (<why>)`, `flip` or `no flip (<why>)`. Exit 0. The agent reads
   the file, because the RTK hook condenses shell output (brief:104).

#### `verify-confirm <job> <key>` (background, at most 25 minutes)

Function `cmd_verify_confirm`. Local: no lease, no Linear. It makes the
runs that decide. The agent has returned by now (or never ran, in a
replay), and it never learns the names of the worktrees used here.

1. Kill recorded groups. Remove the agent's two worktrees. No frozen
   reproduction (the agent never reached red): write
   `confirm: {"none": "base-not-reproduced"}`, exit 0.
2. Take the canonical reproduction from the private store and check its
   hash against `red_sha` (replay: against the shared state).
3. Create two fresh worktrees with new random names, at the base and at
   the head. Prepare both as `verify-prep` does.
4. **Deciding runs**, in the order base, head, base, head, one counted
   result each (playwright: `--repeat-each=2`, first repeat dropped), with
   the clean check around every one.
5. **Committed tests** (section 5, rule 2): once per side.
6. **Fix-only control**, when the change touches a `VERIFY_TEST_INFRA`
   path: set those paths back to their base content in the head worktree,
   run the reproduction once, restore. A failure means the reproduction
   depends on the change's test-side files.
7. **Mutant control**: up to `VERIFY_MUTANTS` candidates from
   `mutation_candidates` over the change's diff (factory:2234-2247), picked
   by a hash of job and head. For each: apply the one-line mutation in the
   head worktree, run the reproduction once, restore the file. A mutant is
   `killed` when a test that flipped no longer passes.
8. Steps 5 to 7 are dropped, in reverse order, when `VERIFY_CONFIRM_WALL`
   would be passed; the record says `not run: time`.
9. Write `confirm` into the private record: every result, health rows,
   screenshot hashes and difference, controls, tool versions, seconds.
   Move logs and screenshots to `verify-private/<job>/<key>/evidence/`.
   Remove both worktrees. Print `CONFIRM: done (<secs>s)`. Exit 0.

Exit 1: an environment failure (an install, a missing browser, the clean
check). The orchestrator runs it once more; after a second failure it goes
on to `verify-collect`, which records `no-run`.

#### `verify-collect <job> <key> [--tokens <n>] [--agent-secs <n>]`

Function `cmd_verify_collect`. Seconds. It writes shared state.

1. `d = load(job)`, `take_lease(d)` for a round. Read the private record.
   Nothing to collect: exit 1.
2. Kill recorded groups. Compute the final verdict from the counted
   results (section 4.6), the regression-test rule (section 5) and the
   controls. The draft supplies `CLAIM`, `OBSERVES` and prose; a missing
   or malformed draft changes nothing but the prose.
3. A replay that did not flip: remove the env, mark `replay failed` for
   this round and head, print `VERIFY: REPLAY-FAILED`, exit 2. The
   orchestrator runs `F verify-env` again and gets an agent env, with the
   replayed files in `prior/`.
4. INCONCLUSIVE in agent mode on the first attempt (not a by-design
   attempt, not a canary; in shadow mode only while the budget says GO):
   remove the env, keep its files for `prior/`, print
   `VERIFY: RETRY <why>`, exit 2.
5. A by-design attempt: a flip is recorded as PASS with
   `bydesign_reproduced: true`; anything else as the by-design result.
6. Write the files:

   ```
   <job>/round-<N>/review-verify.md          gate mode
   <job>/round-<N>/shadow-verify.md          shadow mode (same format)
   <job>/verify/round-<N>/repro/...          convenience copy of the reproduction
   <job>/verify/round-<N>/repro.json, draft.md, runs.jsonl
   <job>/verify/round-<N>/evidence/...       logs, reporter files, health rows, shots
   <job>/verify/screenshots/<state>-before.png, <state>-after.png   latest round
   ```

7. Update the shared state and `save(d)`: `d["verify_runs"][<N>]` in gate
   mode, `d["verify_shadow"][<N>]` in shadow mode (fields in section 6.7).
   `save` then publishes the lens verdict through `project_local`, as for
   every recorded lens (factory:437-445).
8. Remove the verify folder. Mark the record `collected`. The private
   store keeps the canonical reproduction and the evidence until `F gc`.
9. Print `VERIFY: <verdict> (<mode>, <why>, <secs>s)`. Exit 0.

**By design.** `verify-env` (no attempt possible) or `verify-collect`
(after the one attempt) writes this result: the review file with
`VERDICT: INCONCLUSIVE`, `MODE: by-design`, `WHY: by-design:<reason>`, and
the spec's `### Why not` text under `## Reproduction`; and the state
entry.

The shadow file is named `shadow-verify.md` on purpose. The builder acts on
every `review-*.md` with CHANGES (builder:30-32), `project_local` publishes
recorded lenses only (factory:437-445), and `F stats` counts every
`round-*/review-*.md` (factory:2378). A shadow result must reach none of
them.

#### `verify-replay <job> <round>`

Function `cmd_verify_replay`. For the owner or a session, on either Mac.
It writes no state and takes no lease. It takes the reproduction from the
private store, or rebuilds it from the `## Reproduction files` section of
the Linear `verify` document, and refuses (exit 2) when its SHA-256 is not
`verify_runs.<round>.repro_sha`. It then uses the offline path of the
backtest (section 8.1): two worktrees at the recorded base and head, the
deciding runs, and a printed runs table. Exit 0 `REPLAY: flip`, 1
`REPLAY: no flip`.

### 6.4 The plan, the pin and lens selection

| Function | Today | Change |
|---|---|---|
| `verify_mode()` (new) | - | Reads `verify.mode`. Returns `(mode, since)`. Absent or unknown text: `off`. |
| `verify_plan(job)` (new) | - | Parses `## Verification` with `section()` (factory:571-574). Returns `{"kind", "reproducible", "reason", "proof", "surface", "spec_sha", "problems"}`; `spec_sha` is the SHA-256 of the section text. Problems: unknown `Kind`; `Kind` bug/behaviour with `Reproducible: yes` and a proof not in pytest/vitest/playwright, an empty `Surface`, or an empty `### On the base code` or `### With the change`; `Reproducible: no` without a listed reason or without `### Why not`; `Kind: none` without `### Why not`. |
| `cmd_decisions` | Reads `spec.md` only; exits 0, 1 or 2 (factory:969-987) | Mode `off`: unchanged. Otherwise it runs `verify_plan`. **Gate mode:** a missing section or any problem prints `{"error": "spec.md Verification: <problems>"}` and exits 2; then the label rule: when the issue has the label `Bug` and `kind != "bug"`, exit 2 with `issue is labelled Bug: Kind must be bug` (`LinearStore.issue_labels(linear)`, one GraphQL query). **Shadow mode:** the problems are printed as `"verify_problems"` and the exit code stays what the `Decisions needed` section gives. **Pin:** when the result is exit 0 and the plan has no problems, `d = load(job)`, `take_lease(d)`, `d["verify_pin"] = {kind, reproducible, reason, proof, surface_404, spec_sha, at}`, `save(d)`. So in shadow and gate mode `decisions` reads and writes Linear, and can exit 3, 4 or 5 with their usual meaning. |
| `cmd_lenses` | Prints `lenses, ui_files, changed, xmodel` (factory:1099-1106) | Adds `"verify": {"mode", "kind", "reproducible", "proof", "need"}` from the pin. Appends `"verify"` to `lenses` only when `verify_needed(d)`. The orchestrator records exactly what it prints (SKILL:281-283). |
| `verify_needed(d, files)` (new) | - | True when the mode is `gate`, the pinned kind is `bug` or `behaviour`, and the job was created on or after the gate date. Also true when an earlier round of the job already recorded the lens. |
| `lens_problems(lenses, files, rnd)` | Requires `code, security`, plus `ui, ux` for rendered source (factory:1067-1072) | New parameter `need_verify=False`. Also requires `verify` when it is true. |
| `cmd_set` | Checks `lenses:<N>` with `lens_problems` (factory:1957-1963); records them (factory:1972-1973) | Passes `verify_needed(d, files)`. Refuses (exit 1) when the local mode is `off` or `shadow` but an earlier round of this job recorded the `verify` lens: `this Mac's verify mode is weaker than the job's`. |

### 6.5 Verdict parsing, `INCONCLUSIVE`, disputes and stalemates

`cmd_verdicts` (factory:1150-1175). It takes the verify result from the
helper-kept shared state, `d["verify_runs"][<N>]`, never from a local JSON
file an agent could write.

- The first-line check (factory:1164) accepts `VERDICT: INCONCLUSIVE` for
  the `verify` lens only.
- For the `verify` lens, after the existing HEAD and BASE checks:
  - no `verify_runs` entry for the round, or its `head`, `verdict` or
    `review_sha` differs from the review file: problem `not written by
    verify-collect`, exit 2. A hand-written or edited review file never
    counts.
  - `INCONCLUSIVE` with `mode == "by-design"`: no problem. The row reads
    `verify INCONCLUSIVE allowed: not reproducible by design; the merge needs the owner's waiver`.
  - `INCONCLUSIVE` with any other mode: problem
    `INCONCLUSIVE (<why>): escalate`, exit 2.
  - `CHANGES`: exit 1, as for every lens (factory:1170-1171). One
    exception, the **stalemate**: the verify lens is the only lens that is
    not PASS in this round and in the round before, and both results name
    the same still-failing test. Then: problem
    `CHANGES twice on <test>: escalate`, exit 2.
- For the `code` lens: line 4 of `review-code.md` may read
  `VERIFY-PLAN: OK` or `VERIFY-PLAN: DISPUTED <one line>`. In gate mode a
  `DISPUTED` line gives the problem `verification plan disputed: escalate
  to the spec`, exit 2. In shadow mode it is recorded in `verify_shadow`
  and changes nothing.

`INCONCLUSIVE` is allowed only when the job is not reproducible by design:
the pin says so, or the owner did (`verify_reproducible=no`), and the one
attempt did not flip. In every other case the job escalates. A second
agent attempt has already run by then (section 4.6).

It never loops. Section 6.8 lists every outcome with its bound.

What the owner can do with such an escalation:

- Answer with better steps in a comment that starts with `Owner:`. The
  answer reaches the next verifier run as `answers.md` (section 4.1).
- Accept that it cannot be reproduced: `F set <id> verify_reproducible=no`
  from their terminal, then remove the label. The helper stores
  `no:<pin spec_sha>`, so the answer holds for this spec only; a spec
  reopen clears it. The next round records `INCONCLUSIVE` by design, and
  the merge then needs the waiver.
- For a disputed plan or a stalemate: answer which side is right. A
  changed plan goes through `F reopen --to spec`, which re-pins.

### 6.6 `approval_problems` and `F evidence`

`approval_problems` (factory:1677-1704):

- Pass `verify_needed(d, files)` to `lens_problems` (factory:1699).
- In the loop (factory:1700-1703), for the `verify` lens use
  `d["verify_runs"][<round>]`: accept `INCONCLUSIVE` when its `mode` is
  `by-design` and its head is the current head; accept PASS only when its
  head is the current head and `flip` is true. Otherwise:
  `verify review is not PASS on head <head9>`.

`cmd_evidence` (factory:2604-2663) reads only the shared state, so both
Macs answer the same (state-design:217-227):

- Pass `verify_needed(job, files)` to `lens_problems` (factory:2639-2642).
  A job created on or after the gate date with no `verify_pin`:
  `EVIDENCE: NONE no verification plan (job created after the gate date)`.
  This catches a job that a Mac left on `off` or `shadow` let through.
- In the loop (factory:2648-2653), for the `verify` lens:
  - verdict PASS on the PR head, and `verify_runs[<round>]` has that head
    and `flip` true: fine.
  - verdict INCONCLUSIVE on the PR head, `verify_runs[<round>].mode ==
    "by-design"`, and `job["verify_ok"] == "waived:<PR head>"`: fine.
  - INCONCLUSIVE by design without the waiver:
    `EVIDENCE: NONE verification is INCONCLUSIVE by design on PR head <head9>; the owner waives it (F set <job> verify_ok=waived)`.
  - anything else: `EVIDENCE: NONE verify review does not PASS on PR head <head9>`.
- A job created before the gate date, or on a Mac whose mode is not
  `gate`, is judged exactly as today. Open PRs are not affected by the
  rollout.

`scan_pr_body` (factory:1417-1422), called by the push preflight
(factory:1530), `pr-create` (factory:1794) and `pr-edit` (factory:1818):
new parameter `d`. When the lens was needed, `pr-body.md` must contain the
line `verify_runs[<round>]["pr_line"]` exactly. Otherwise the problem is
`pr-body.md lacks the line: <line>`. The orchestrator fixes its own
`pr-body.md` and retries (SKILL:451).

### 6.7 Job state, `set`, `reopen`, `gc`, `stats`, `doctor`

New shared fields (in the Linear document, state-design:36-53):

| Field | Written by | Meaning |
|---|---|---|
| `verify_pin` | `cmd_decisions` | `{kind, reproducible, reason, proof, surface_404, spec_sha, at}` |
| `verify_runs.<round>` | `verify-collect`, `verify-env` (by-design) | `{verdict, why, head, base, mode, proof, runner, flip, repro_sha, review_sha, spec_sha, failing, held_out, revised, controls, overclaim, bydesign_reproduced, secs, agent_secs, tokens, runs, attempts, shots, pr_line}` |
| `verify_shadow.<round>` | the same, in shadow mode | the same, or `{skipped: <why>}`, plus `plan_disputed` |
| `verify_ok` | the owner | `waived:<PR head>` |
| `verify_reproducible` | the owner | `no:<pin spec_sha>`, or absent |
| `verify_review` | the owner | `real`, `false-alarm` or `unclear`: the owner's reading of a shadow result (section 8.2) |
| `verify_shots` | a session | number of verifier screenshot states posted to Linear |
| `model_verify` | a session | the verifier's model id, like the other roles (SKILL:128-133) |

`failing` holds at most five test ids. Each round entry is about 600
bytes; three rounds stay far under the 16 KB target (state-design:278). No
path and no port goes into it (state-design:69-71). Machine-local: the
private records and store, the verify folders, the worktrees and the
`verify/` folder of the job.

| Function / constant | Today | Change |
|---|---|---|
| `HELPER_KEYS` | factory:1857-1858 | add `verify_pin`, `verify_runs`, `verify_shadow` |
| `OWNER_KEYS` | factory:1861-1862 | add `verify_reproducible` (`cmd_set` stores `no` as `no:<pin spec_sha>`) and `verify_review` (one of three words) |
| `WAIVABLE` | `pr_review, screenshots` (factory:1863) | add `verify_ok`. The existing waiver code stores `waived:<PR head>` and refuses a session (factory:1930-1940). |
| `SESSION_KEYS` | factory:1866 | add `verify_shots`; in `session_set_problem`, digits only, as for `screenshots` (factory:1897-1898) |
| `MODEL_KEY` | `model_[a-z]+` (factory:1867) | no change; `model_verify` matches |
| `cmd_reopen` | clears `pr_review, pr_review_changes, screenshots` when the code may change (factory:2151-2152) | also clear `verify_ok` and `verify_shots`. With `--to spec`: also clear `verify_pin` and `verify_reproducible`; the next `F decisions` pins again. |
| `doc_bodies` | four groups; `reviews` = `round-*/review-*.md`, `pr-review-*.md`; each cut at `DOC_MAX` without notice (factory:456-483) | `reviews` leaves out `review-verify.md`. New fifth group `verify` = `round-*/review-verify.md`, `round-*/shadow-verify.md`. When that group passes `DOC_MAX`, whole older rounds are left out, oldest first, and the document starts with a line that says which. |
| `cmd_gc` | removes `canary-*` and `review-*` worktrees older than a day (factory:2450-2454) | first kill recorded groups of dead envs; also remove `verify-*` worktrees and `VERIFY_DIR/*` folders older than a day; the private store of jobs in `DONE`; `<job>-verify*` venvs of jobs in `DONE` or parked |
| `cmd_stats` | per lens review counts, canaries (factory:2373-2396) | add a `verify` block from `verify_runs` and `verify_shadow` of all jobs: counts per verdict, `why` and mode; agent-mode INCONCLUSIVE rate; overclaims of both kinds; mutants killed; by-design jobs that were reproduced; revisions after the head; median and p90 of `secs`, `agent_secs` and `tokens`; share of jobs per `kind`; and the agreement table of section 8.2. Add `fooled` and `no-repro` to the canary counters (factory:2391). |
| `cmd_budget` | prints and exits (factory:2555-2601) | split out `budget_state() -> dict`; `cmd_budget` prints it; `verify-env` and `verify-collect` call it |
| `cmd_sheets` | pairs `<state>-before.png` / `-after.png` in `screenshots/` (factory:2162-2182) | flag `--verify`: source `<job>/verify/screenshots/`, output `<job>/verify/screenshots/sheets/` |
| `cmd_doctor` | host, key, Linear (factory:2998-3010) | add the verify mode and gate date, `uv`, `corepack`, `/usr/bin/sandbox-exec`, Node 24 at `VERIFY_PATH`, and whether Chromium is in the Playwright cache |
| `summary` | attachment subtitle (factory:363-376) | add `verify <verdict>` for the current round, when recorded |
| `run_group` | `(args, timeout, cwd)` (factory:1235-1255) | add `env` and `on_start` (section 6.1) |
| `main` | dispatch (factory:3013-3054) | add `verify-env`, `verify-prep`, `verify-run`, `verify-confirm`, `verify-collect`, `verify-replay`, `verify-mode` |
| module docstring | command list (factory:11-88) | add the seven commands |

New command `verify-mode [off | shadow | gate [--since <date>]]`: without
an argument it prints the mode. With one it writes `verify.mode`, and only
for the owner at their terminal (`is_owner`, factory:635-643). `gate`
stores today's date, or the date given, as the gate date. The file is per
Mac, like `xmodel.off` (factory:134): the factory has no shared record
outside a job. Three rules keep two Macs from disagreeing silently: the
second Mac is set with `--since <the first Mac's date>`; `F set lenses`
refuses a weaker local mode than the job already recorded (section 6.4);
and `F evidence` on a gated Mac requires a plan and the lens for every job
created on or after the gate date, whatever the other Mac did
(section 6.6).

### 6.8 Exit codes, and why nothing loops

No new exit code. The existing meanings hold (SKILL:49-58):

| Command | 0 | 1 | 2 |
|---|---|---|---|
| `verify-env` | env made or handed back, or result recorded | nothing to run; `fatal: true` means gate mode cannot go on | usage; the pinned plan or a stored reproduction changed |
| `verify-prep` | prepared | failed (reason in the record) | usage |
| `verify-run` | the phase ran (read `last-run.json`) | refused: limit, unchanged files, revision limit, environment, changed worktree | bad `repro.json`, overlay or lint |
| `verify-confirm` | done, or nothing to confirm | environment failure | usage |
| `verify-collect` | collected, any verdict | nothing to collect | `RETRY` or `REPLAY-FAILED`: one more `verify-env` |
| `verify-replay` | flip | no flip | usage; the reproduction does not match its hash |
| `verdicts` | all PASS (or verify INCONCLUSIVE by design) | a CHANGES | incomplete, stale, or a row that says `escalate` |
| `decisions` | no decision needed | decisions needed | a section is missing or malformed (`Verification` too, in gate mode) |

3, 4, 5 and 6 keep their meaning for `verify-env`, `verify-collect` and,
in shadow and gate mode, `decisions`. `verify-prep`, `verify-run`,
`verify-confirm` never return 3, 4 or 5: they touch neither a lease,
Linear nor GitHub.

Every outcome an unattended loop can meet, and its bound:

| Outcome | Rule | Bound |
|---|---|---|
| `verify-env` exit 1, no `fatal` | go on without the lens | - |
| `verify-env` exit 1, `fatal` | run it once more; then escalate DEFECT with its `why` | 2 |
| `verify-env` exit 2 | escalate DEFECT (the plan or a stored reproduction changed) | 1 |
| `verify-prep` exit 1 | nothing to do: `verify-run` reports it, and the agent writes its draft | - |
| the agent calls `verify-run` again and again | the helper refuses after 12 calls, 8 phases or 20 minutes, and never runs unchanged files twice | 12 calls |
| a killed `verify-run` or `verify-confirm` | the next helper call kills its recorded groups and starts clean | - |
| `verify-confirm` exit 1 | run it once more; then collect | 2 |
| `verify-collect` exit 2 `RETRY` | `verify-env`, a fresh agent, confirm, collect | `VERIFY_ATTEMPTS` = 2 per round and head |
| `verify-collect` exit 2 `REPLAY-FAILED` | `verify-env` (now an agent env), then as above | 1 per round and head |
| `verify-collect` exit 1 | go on; `F verdicts` then decides | - |
| `verdicts`: verify `MISSING` or `not written by verify-collect` | run `F verify-collect` once; when it has nothing, `F verify-env` once and follow its answer; still so: escalate DEFECT | 2 |
| `verdicts`: a row with `escalate` | escalate DEFECT now (step 7); never re-run the verifier | 1 |
| `verdicts`: verify CHANGES | rework, as for every lens | the round cap (factory:137), and the stalemate rule ends it one round earlier |
| a tool call refused by the permission check or a hook | the agent writes its draft and names it; the result is INCONCLUSIVE; never worked around (SKILL:732-733) | 2 attempts, then escalate |
| budget WAIT | shadow, canary, backtest and the by-design attempt skip; a required gate run goes on | - |

The escalation is `KIND: DEFECT`: "a review not PASS on the branch head"
(policy:79-82). The loop resumes it only after the owner removed the label
(SKILL:624-629).

### 6.9 Text changes outside the helper

**`swe-factory/SKILL.md`**

1. Pieces (SKILL:21-22): add `verifier` to the agent list. Add one bullet:
   "The verify lens: `factory-verifier` writes a reproduction that is red
   on the base. The helper runs it on base and head and computes the
   verdict."
2. What a session may `F set` (SKILL:71-78): add `verify_shots=<number>`.
   Say that `verify_ok` and `verify_reproducible` are the owner's.
3. Roles (SKILL:130-131): add `verify`.
4. Step 2b table (SKILL:186-190): the exit 2 row becomes "a section
   (`Decisions needed`, or `Verification` in gate mode) is missing or
   malformed". Add a row for exits 3, 4 and 5 with their usual actions.
5. Step 4 (SKILL:271-276): after `F set ... lenses:<N>=...`, add
   `F verify-env <id> <N>` and this table:

   | Result | Action |
   |---|---|
   | exit 0, `"run": "agent"` | in the lens message: spawn `factory-verifier` with exactly the printed fields (section 4.1), and start `F verify-prep <id> <N>` in the background. When the verifier returned: `F set <id> model_verify=<model id>`, then `F verify-confirm <id> <N>` in the background. |
   | exit 0, `"run": "replay"` | in the lens message: start `F verify-confirm <id> <N>` in the background |
   | exit 0, `"run": "confirm"` or `"collect"` (a resumed env) | start `F verify-confirm`, or go straight to collect |
   | exit 0, `"run": "none"` | nothing to spawn; the result is recorded |
   | exit 1, no `fatal` | go on without it |
   | exit 1, `"fatal": true` | run it once more; a second one escalates DEFECT with its `why` |
   | exit 2 | escalate DEFECT with the message |

   After every lens returned and `verify-confirm` exited, and before
   `F verdicts`:

   ```
   F verify-collect <id> <N> --tokens <n> --agent-secs <n>
   ```

   with the token count and duration the Agent tool reported for the
   verifier (leave them out for a replay). Exit 2: run `F verify-env`
   again and follow its answer once more. Exit 1: nothing was collected;
   go on. Never pass the verifier the job folder, the job id, the head, or
   any other field.
6. Verdicts table (SKILL:318-322): add the two verify rows of section 6.8.
7. Rework message (SKILL:329-333): add "For `review-verify.md`, see the
   objection rule in your instructions."
8. Step 4b (SKILL:341-371): next to `F canary <id>`, run
   `F verify-env <id> canary` (section 8.4).
9. Step 6.1 (SKILL:426-428, 430-439): under `## Review`, add the line
   `F show` gives as `verify_runs.<round>.pr_line`, verbatim. Under
   `## Provenance`, add the row `Verification | <model_verify, or "replay", or "by design">`.
10. Step 6.4 (SKILL:482-497): when `F sheets <id> --verify` prints sheets,
    upload them the same way and post one more comment on the Linear
    issue: `Factory verifier screenshots for #<pr> (base on the left, head
    on the right):`. Then `F set <id> verify_shots=<number of states>`.
11. Resuming, phase `review` (SKILL:551): "`F verify-env` hands back an env
    with `"resumed": true`: follow its `run` value."
12. Unattended differences (SKILL:720-733): "A draft PR whose verify result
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
  DEFECT. Read `## Controls` and `## Lint flags, revisions, similarity`
  too: no mutant killed, a revision after the head was shown, or a high
  similarity to a test of the change each need a second look."

**`factory-reviewer-code.md`**

- Header: line 4 of `review-code.md` is `VERIFY-PLAN: OK` or
  `VERIFY-PLAN: DISPUTED <one line>`.
- Add under "What to look for" (reviewer-code:53-69):

  > **Verification plan**: write `VERIFY-PLAN: DISPUTED` when the spec says
  > `Kind: none` but the diff changes what a user, an API client or a CLI
  > user observes, or when it says `Reproducible: no` where a pytest,
  > vitest or Playwright proof with fixtures looks possible. This is a
  > header line, not a finding: the builder cannot change the spec. Never
  > read `review-verify.md` or `shadow-verify.md` in this round's folder.

**`factory-builder.md`**: the paragraph in section 5.

**`factory-spec-writer.md`**: section 3.1.

**`policy.md`**: the P6 sentence in section 3.2.

**`LINEAR-STATE-DESIGN.md`**: add the fields of section 6.7 to the field
table; add `verify-prep`, `verify-run`, `verify-confirm` to the "Local
tools" row (state-design:215); move `decisions` out of that row; add the
fifth document to the addendum (state-design:348-357).

**`gh-guard`** (part of the install, not optional). The verifier has Bash
inside checkouts of a public repo, and the blueprint's own instinct is to
attach evidence to the PR (blueprint:277). The factory-worktree pattern
covers only `factory-<date>-<slug>` folders (gh-guard:143). Extend it to
`verify-<hex>-<hex>` and `review-<hex>`, so `git push`, `gh pr comment`
and the other guarded commands are denied from them as from a job
worktree. Add tests to `tests/test_guard.py`.

---

## 7. Evidence handling

- **Logs.** Each invocation writes its combined output and its reporter
  file into the helper's private store, and `verify-collect` copies them to
  `<job folder>/verify/round-<N>/evidence/`. They stay on the home Mac
  (state-design:55-61). Logs carry local paths; they are never published.
- **The review file is the portable evidence.** `review-verify.md` holds
  what a reader needs to check or repeat the proof without the home Mac:
  both SHAs, the hash of the reproduction, the whole reproduction files,
  the exact command, the environment dict, the hashes of the plugin and
  the templates, and the versions of python, pytest, node, vitest and
  Playwright. It goes to its own Linear document, `Factory <id> · verify`,
  so the 200,000-character cut of the `reviews` document
  (factory:456, factory:483) cannot truncate it silently. The shared state
  holds `repro_sha` and `review_sha`, the SHA-256 of the review file, so a
  review file edited after the collect is rejected by `F verdicts`
  (section 6.5). `F verify-replay <job> <round>` repeats the proof on
  either Mac (section 6.3).
- **Screenshots.** The verifier's Playwright run writes
  `shots/<state>.png` per side. `verify-collect` copies each state that has
  both sides to `<job folder>/verify/screenshots/<state>-before.png` (base)
  and `<state>-after.png` (head). `F sheets <id> --verify` builds the same
  side-by-side sheets as for the builder's pairs (factory:2162-2182). The
  orchestrator uploads them to the Linear issue with `prepare_file_upload`
  and `F put-upload`, exactly as today (SKILL:482-497). `put-upload` sends
  only files under the factory folder (factory:2188-2190). Linear is
  private. Nothing is uploaded to GitHub.
- **The verifier's screenshots are not a gate of their own.** The existing
  `screenshots` gate for UI changes stays as it is (factory:2643-2647).
  `verify_shots` only records that the upload happened, so no pass posts
  them twice.
- **GitHub.** One line in the PR body, written by the helper and scanned
  like the rest of the body (factory:1417-1422):
  - PASS: `Verification: reproduced on base <base9>, fixed on <head9> (<runner>, <n> test(s), 2 runs per side).`
  - by design: `Verification: not reproduced (<reason>); waits for the owner's waiver.`

  It holds no path, no model name and no session link, so it passes `scan`
  (factory:1357-1376); a helper test runs `scan` over every form of the
  line. The verifier's model appears only in `## Provenance`
  (factory:1352-1354). No PR comment, no commit and no attachment is added.
- **Nothing of the verifier is ever committed or pushed.** Its worktrees
  are detached and removed. `F push` publishes only the job branch
  (factory:1740). `gh-guard` denies a push or a PR comment from a verify
  worktree (section 6.9).

---

## 8. Rollout

### 8.0 Install

1. Build `bin/factory.next`, the plugin, the import check, the templates,
   the agent file, the `gh-guard` pattern and the text changes. Run the
   helper tests and the guard tests (section 9). Build order:
   (a) the plan, the pin, `decisions`, `lenses`, `verify-mode`;
   (b) `run_group` with `env` and recorded groups; the environment, the
       sandbox, the clean check; `verify-env`, `verify-prep`, `verify-run`,
       `verify-confirm`, `verify-collect` with pytest;
   (c) the gates: `verdicts`, `approval_problems`, `evidence`, the PR line;
   (d) vitest and the type check; Playwright, the health file,
       `sheets --verify`;
   (e) replay, the held-out rule, the objection path, `verify-replay`;
   (f) the controls, the canary, the backtest, `stats`.
2. Install on both Macs. `F doctor` on each must show the same verify mode
   and gate date, Node 24, `sandbox-exec` and Chromium. A Mac with the old
   helper would ignore the verify fields in `F evidence`, so no Mac may run
   the merge loop with the old helper once any job is gated.
3. `F verify-mode off` (the default). Nothing changes yet.

### 8.1 Stage 0: spikes and backtests by hand

The blueprint says to run the verifier by hand on a few PRs before it
becomes a required step (blueprint:354, blueprint:365).

**Spikes.** Each has an exit criterion.

- **S1 Playwright path, on both Macs.** Frozen install in a verify
  worktree; `verify-ready.txt` answers on the base and on the head; two
  `verify-run` calls in a row, one `verify-confirm` and one
  `verify-collect` on a Playwright proof are all accepted by the clean
  check, with `frontend/next-env.d.ts` rewritten in between (M12). The
  `VERIFY_IGNORED_OK` list is completed from what the runs leave behind.
- **S2 Classifier fixtures.** Record the reporter files of the pinned
  vitest (`^3.2.6`, repo:frontend/package.json:123) and Playwright
  (`^1.59.1`, repo:frontend/package.json:83) for these shapes, and keep
  them as test fixtures. vitest: the 12 shapes of M6 plus a missing named
  export. Playwright: a pass; a failed `expect` on a page that renders; a
  page that does not compile; a document that answers 500; a `pageerror`;
  an unanswered `/api/` call; a timeout. Confirm the selector of Next's
  error dialog, and that the venv's pytest accepts `-p no:timeout`.
- **S3 Type check.** `tsc --noEmit` with the generated config on a real
  component reproduction: it reports `TS2305` for a missing named export
  and ends within 60 s. When it is slower, see open decision D13.
- **S4 Sandbox.** The full profile, file-read denials included, with all
  three runners. Try to narrow the loopback rule to the env's own ports.
- **S5 Calls and kills.** A subagent may call `F verify-run` (risk R8); a
  call with `timeout: 600000` runs to its end; a `verify-run` and a
  `verify-confirm` killed in the middle leave no process group, no bound
  port, and the next call recovers.
- **S6 Cost.** Measure one venv build, and the tokens and duration of each
  backtest's agent run.

**Backtest.** `F verify-env <job> backtest --proof <pytest | vitest |
playwright> [--head <sha>] [--expect PASS | CHANGES]` works on a parked or
merged job whose worktree and venv are gone: `F gc` removes both for a
merged job (factory:2430-2449), and `job_worktree` exits 1 without the
worktree (factory:1109-1116). So the backtest has its own path, which
`verify-replay` shares:

- It never calls `job_worktree`. Git runs with the repo as cwd, as `F gc`
  does (factory:2444).
- Head: `--head`, else the job's `pushed_head`, else `refs/pull/<pr>/head`
  after `git fetch origin pull/<pr>/head`. Base: the job's `base_sha`; for
  an earlier round's head, the base recorded with that round's verdicts.
- The plan check is skipped: old specs have no `## Verification` section,
  and the agent works from the acceptance criteria (section 4.3, step 1).
  The proof comes from `--proof`. The spec comes from the job folder, or
  from the Linear `spec` document when the folder is gone.
- The helper builds the venv itself (one for both sides when the
  requirement files are equal) and runs the frozen install for Node proofs.
- It takes no lease and writes no Linear state. It skips when the budget
  says WAIT. `F verify-collect <job> backtest` appends one row to
  `verify-backtest.jsonl`: job, head, base, proof, verdict, why, controls,
  seconds, tokens, `expect`, `match`, and two fields the owner fills in by
  hand, `owner_verdict` and `owner_note`.

Run it on:

- three merged fix PRs, expected PASS: one backend, one frontend logic,
  one rendered UI;
- two **earlier heads that a later round fixed**, expected not PASS: a
  round head recorded in the job's `verdicts` whose review asked for a
  behaviour fix. These are the ground truth for a wrong PASS: on such a
  head the fix was known to be incomplete.

Exit: every spike meets its criterion; all five backtests reach a final
verdict; each result matches its expectation, or the owner has read why
not and filled in `owner_verdict`; no worktree, process, port or folder is
left over.

### 8.2 Stage 1: shadow mode

`F verify-mode shadow` on both Macs. The spec writer now writes the
section, `F decisions` checks and pins it, and the verifier runs in every
round of every job that needs it. Its result goes to `shadow-verify.md`
and `verify_shadow`. It gates nothing: a malformed section does not stop
the spec stage, and the builder, the approver, `F verdicts`, `F push` and
`F evidence` never see a result.

Run it until **10 jobs** needed the verifier with `Reproducible: yes`, or
for **14 days**, whichever comes first. At least 2 proofs must be
Playwright; Playwright backtests on merged UI PRs count toward the 2,
because only 5 of the 22 current job worktrees touch the frontend and
version 1 proves UI only on fixture and public pages (M18, risk R10).

| Metric | Source | Target for gating |
|---|---|---|
| Agreement with the other lenses | `F stats`: per round, a 2 x 2 table, verify PASS or not against "every other lens PASS" or not | reported; the owner reads every round where the others passed and verify did not |
| False alarms | **the owner, by hand**: for each shadow CHANGES or agent INCONCLUSIVE, `F set <id> verify_review=real` or `false-alarm` or `unclear` from their terminal; `F stats` counts them | at most 2 false alarms in 10 jobs |
| Wrong PASS | the backtests on earlier heads (8.1), and every shadow PASS on a head that a later round or a later bug report showed to be broken, marked by the owner the same way | 0 |
| Agent-mode INCONCLUSIVE rate, by `why` | `F stats` | at most 20 % after the repair attempt |
| By-design rate, and by-design jobs reproduced anyway | `F stats` | reported; over 30 % by design means the proof types are too narrow (D5); any reproduced by-design job means the spec writer's rule needs work |
| Overclaims of both kinds | `F stats` | reported; the helper already overrules each |
| Mutants killed | `F stats`: per PASS, `k/n` | reported; decides D11 |
| Revisions after the head was shown | `F stats` | reported; decides D9 |
| Time | `F stats`: `secs` and `agent_secs`, median and p90, agent and replay apart | agent median at most 15 min, p90 at most 30 min, confirmation median at most 6 min |
| Tokens | `F stats`: `tokens` per verifier run, median and p90 | the target the owner set after stage 0 (D16) |
| Hygiene | `F doctor` and `F gc` dry run after each job: leftover `verify-*` worktrees, verify folders, recorded groups | zero |
| Kind share | `F stats`: jobs per `Kind` | reported; a jump in `none` needs a look |

`verify_review` is one more owner key (section 6.7's `OWNER_KEYS`), with
the three values above. It is the only hand-filled field.

### 8.3 Stage 2: gating

The owner switches when the targets hold: `F verify-mode gate` on one Mac,
`F verify-mode gate --since <that date>` on the other.

- Jobs created on or after the gate date need a pinned plan and, for kind
  `bug` or `behaviour`, the lens. `F set lenses`, `F verdicts`, `F push`
  and `F evidence` enforce it.
- Jobs created before the gate date, and PRs already open, are judged as
  today. Nothing is gated after the fact.
- Back out with `F verify-mode shadow` or `off` on both Macs. A PR that is
  stuck on a gated result is released by the owner's `verify_ok=waived`.
- Review after 20 gated jobs: `VERIFY_COMMITTED_FLIP` (D3),
  `VERIFY_MUTANT_GATE` (D11), `VERIFY_BYDESIGN_ATTEMPT` (D12).

### 8.4 Controls on every PASS, and a canary for the verifier itself

A reproduction can flip and still prove little: it may depend on the
change's own test-side files, or assert something that any version of the
change satisfies. Two controls run in `F verify-confirm` on **every**
result that would be a PASS, with no agent (section 6.3):

- **Fix-only tree.** When the change touches test-side files
  (`VERIFY_TEST_INFRA`: `conftest.py`, `frontend/src/test/`, fixtures,
  mocks, `app/visual-test`, `e2e`), the reproduction must also pass on the
  head with those files set back to the base. It gates from the first
  gated job: a failure is INCONCLUSIVE `depends-on-test-files`.
- **Mutants.** Up to three one-line mutations of the fix, made with the
  existing `MUTATIONS` on added non-test lines (factory:2216-2247). The
  review reports `killed k of n`. It ships as a report: a mutation can
  leave the spec's behaviour intact, so a survivor is not always a weak
  test. With `VERIFY_MUTANT_GATE` on, a PASS needs at least one killed
  mutant whenever at least one exists (open decision D11).

The first draft's canary planted a full revert of the fix. That head has
the base's product code, so no reproduction can flip on it, whatever it
asserts: "caught" was true by construction, and the agent could tell a
canary by its diff of test files only. The canary now plants a broken fix
that looks like the real one.

`F verify-env <job> canary`, at step 4b, after `F verdicts` exited 0:

- Due when fewer verifier canaries were scored than
  `ceil(jobs with an agent-mode verify result / VERIFY_CANARY_EVERY)`, the
  same pacing as the reviewer canary (factory:2249-2254). Not due, or the
  budget says WAIT: `{"due": false}`, exit 1.
- The job's final round has a verify PASS (gate or shadow) whose mutant
  control killed at least one mutant. Otherwise
  `{"due": true, "made": false}`, exit 1.
- The planted head is the real head with **one mutant the job's own
  reproduction killed**: the fix's surface is intact, and its behaviour is
  known to be broken for what the spec asks. The last commit is amended,
  so the log looks the same, as the reviewer canary does
  (factory:2284-2285).
- It never replays, and it gets one attempt. `repro/` starts empty; the
  agent writes its own reproduction on the base, as in a real run, and
  sees the planted head only after its reproduction is frozen. The printed
  fields are the same as a real run's. The orchestrator spawns a fresh
  `factory-verifier` with them and nothing more, as for the canary
  reviewer (SKILL:366-367), in the same message as the approver; then
  `F verify-confirm <job> canary` and `F verify-collect <job> canary`.
  Never record `model_verify` from it.

`F verify-collect <job> canary` scores it and writes nothing into the job:

| Final verdict on the planted head | Result |
|---|---|
| CHANGES, or INCONCLUSIVE `invalid-on-head` or `flaky` (the broken fix did not pass) | `caught` |
| INCONCLUSIVE `base-not-reproduced` (no red reproduction at all) | `no-repro` |
| PASS (the reproduction passes on a fix known to be broken) | `fooled` |

One row goes to `canaries.jsonl` with `lens: "verify"` and the mutation,
beside the reviewer canaries (factory:2352-2354). The score never changes
the job's outcome (SKILL:370). A `fooled` result is reported to the owner
with both reproductions, and blocks the switch to gating until it is
explained. What the canary adds to the mutant control: it tests the whole
chain with a fresh agent, including the one revision the agent may make
after it sees the head, which is where a test could be weakened.

---

## 9. Tests and acceptance criteria

### 9.1 Helper tests

Add to `tests/test_factory.py`, with the existing helpers: `FakeLinear`
(tests:30), the `jobs` fixture (tests:95), `make_job` (tests:116),
`as_owner` (tests:134), `sh` (tests:527), `evidence_job` (tests:1256) and
`git_repo` (tests:1469). `FakeLinear` gets an `issue_labels` method. Fake
the runners by monkeypatching `run_group`, except in the smoke tests.

Plan, pin and lens selection:

1. `test_verification_section_parses_every_field`, with a stable `spec_sha`.
2. `test_verification_section_problems` (parametrized over the problems of
   section 6.4).
3. `test_decisions_gate_exits_2_and_shadow_keeps_its_exit_code` for the
   same malformed spec; mode `off` does not read the section.
4. `test_decisions_refuses_kind_none_on_a_bug_labelled_issue` in gate mode;
   Linear down exits 4.
5. `test_decisions_pins_the_plan_only_on_exit_0`.
6. `test_changed_section_after_the_pin_exits_2_in_verify_env`.
7. `test_reopen_to_spec_clears_the_pin_and_verify_reproducible`.
8. `test_no_runner_is_ignored_when_backend_or_frontend_changed`.
9. `test_lenses_lists_verify_only_when_needed`: gate mode and a job created
   after the gate date; not in shadow; never for `Kind: none`.
10. `test_set_lenses_refuses_a_round_without_verify_when_needed`, and
    `test_set_lenses_refuses_a_weaker_local_mode`.
11. `test_verify_mode_only_the_owner_sets_it`; `gate` stores the date.

Env and inputs:

12. `test_verify_env_creates_only_the_base_worktree_with_a_neutral_name`:
    real git repo; neither path nor folder holds the job id, `base` or
    `head`; no head worktree exists.
13. `test_verify_env_folder_holds_only_spec_and_owner_answers`: a file with
    `## The factory asked`, `### Why` and `## The owner answered` gives
    only the owner's text; no `build.md`, review or decision is copied.
14. `test_objection_section_is_the_only_build_text_passed_on`, cut at 40
    lines, and it forces agent mode.
15. `test_verify_env_by_design_makes_one_attempt_then_writes_inconclusive`;
    no attempt when the budget says WAIT.
16. `test_verify_env_refuses_a_second_run_on_a_collected_head`.
17. `test_verify_env_resumes_agent_confirm_and_collect_states`, and
    replaces a stale env after killing its groups.
18. `test_verify_env_shadow_skips_on_budget_wait_and_gate_does_not`.
19. `test_replay_needs_an_earlier_flip_and_a_matching_hash`: a stored
    reproduction edited on disk exits 2; an earlier `still-fails` gives an
    agent env.

Runs:

20. `test_verify_run_refuses_an_overlay_path_that_exists_on_either_side`.
21. `test_lint_hard_rules` (parametrized: `hasattr`, broad `except`,
    `os.getcwd`, `os.environ`, `__file__`, `open`, `importlib`, `.only`,
    `process.env`, an `fs` import) and `test_lint_soft_rules_only_flag`.
22. `test_clean_check` (parametrized, real git): a moved `HEAD`, an edited
    tracked file, an `assume-unchanged` edit and an ignored `.env.local`
    each give `tampered`; a rewritten `frontend/next-env.d.ts` is restored
    and accepted; `node_modules` and `.next` are accepted.
23. `test_runner_environment`: a fake secret in `os.environ` is absent from
    the child; `HOME` is an empty folder; `PATH` is the constant; the argv
    starts with `sandbox-exec`; no variable or path holds `base` or `head`.
24. `test_two_phases`: no head worktree before red; red needs two
    `assert-fail` results; the head worktree and `change.diff` (without
    test and instruction files) appear at red; the green phase runs the
    frozen hash.
25. `test_verify_run_never_runs_unchanged_files_twice_in_a_phase`.
26. `test_one_revision_after_the_head_is_allowed_and_recorded`; a second is
    refused.
27. `test_verify_run_limits`: calls (refused ones count), phases, the wall,
    and a phase that would end after the wall.
28. `test_verify_run_waits_for_prep_and_reports_its_failure`.
29. `test_killed_verify_run_leaves_no_group_and_the_next_call_recovers`
    (real processes; also for `verify-confirm`).
30. `test_import_check_marks_a_missing_symbol_wrong_fail` (real venv).
31. `test_classify_pytest_real_plugin_smoke`: real pytest through `uv run`,
    the 15 shapes of M7, plus `connect_ex`, `create_connection`, `AF_UNIX`
    and an unbound loopback port.
32. `test_classify_vitest_reports`: the fixtures of spike S2; jest-dom
    matchers count, `getBy` errors and timeouts do not, colour codes are
    stripped.
33. `test_vitest_type_check_marks_a_missing_export_wrong_fail`.
34. `test_classify_playwright_reports_and_health`: a 500 document, the
    error dialog, a `pageerror`, an unanswered `/api/` call and a compile
    error in the dev-server log each give `wrong-fail` although the error
    text starts with `Error: expect(`; a 404 document counts only with
    `(404 on the base)` in the pinned surface.
35. `test_node_install_runs_in_each_worktree`: a diff under `packages/`
    resolves `@nous/chat-runtime` to a different path per side.
36. `test_one_shared_verify_venv_when_requirements_are_equal`.

Confirmation and verdict:

37. `test_confirm_uses_fresh_worktrees_and_the_private_copy`, in the order
    base, head, base, head; an edit in the agent's folder after red changes
    nothing.
38. `test_verdict_table` (parametrized over the nine rows of section 4.6):
    a head that failed once of four is `flaky`, not CHANGES; a head
    `wrong-fail` is `invalid-on-head`; the draft's `CLAIM` never changes a
    row; both overclaim counters are recorded.
39. `test_playwright_pass_needs_a_differing_screenshot_pair`, and a base
    image from an unclean test does not count.
40. `test_playwright_proof_cannot_be_downgraded`.
41. `test_fix_only_control_fails_a_reproduction_that_needs_test_files`.
42. `test_mutant_control_reports_killed_and_gates_only_when_switched_on`.
43. `test_controls_are_dropped_first_at_the_confirm_wall`.
44. `test_collect_retry_once_then_records_inconclusive`.
45. `test_replay_failure_falls_back_to_one_agent_env_with_prior_files`.
46. `test_held_out_test_is_required_after_still_fails`.
47. `test_collect_changes_when_the_change_adds_no_runnable_test`:
    `backend/tests/__init__.py` and a fixture JSON do not count.
48. `test_committed_flip_is_reported_and_gates_only_when_switched_on`.
49. `test_collect_writes_files_state_and_removes_the_env`; `tokens` and
    `agent_secs` are stored.
50. `test_shadow_result_goes_to_shadow_file_and_never_to_verdicts`.
51. `test_review_file_holds_whole_files_and_a_rerun_block`, and
    `test_verify_document_drops_old_rounds_with_a_notice`.
52. `test_verify_replay_rebuilds_from_the_document_and_checks_the_hash`.

Gates:

53. `test_verdicts_accepts_inconclusive_only_by_design`.
54. `test_verdicts_reads_shared_state_not_a_local_file`: a hand-written or
    edited review file gives `not written by verify-collect`.
55. `test_verdicts_rejects_a_stale_verify_head`.
56. `test_verdicts_escalates_a_stalemate_and_a_disputed_plan`; a disputed
    plan changes nothing in shadow mode.
57. `test_push_needs_verify_pass_on_the_head_when_gated`.
58. `test_evidence_needs_verify_pass_or_a_waived_by_design_result`: an
    older head and a waiver for an older head are refused.
59. `test_evidence_needs_a_plan_for_jobs_created_after_the_gate_date`, and
    is unchanged for older jobs.
60. `test_evidence_same_on_both_macs_with_verify`.
61. `test_only_the_owner_sets_verify_ok_reproducible_and_review`.
62. `test_reopen_clears_the_verify_waiver`.
63. `test_pr_body_needs_the_verification_line_when_gated`, and
    `test_pr_line_passes_the_privacy_scan`.

Canary, backtest, cleanup, hygiene:

64. `test_verify_canary_plants_a_killed_mutant_and_keeps_the_log`.
65. `test_verify_canary_scores_caught_no_repro_and_fooled`.
66. `test_backtest_runs_without_worktree_and_venv_and_writes_no_state`.
67. `test_gc_kills_recorded_groups_and_removes_verify_leftovers`.
68. `test_stats_reports_verify_and_shadow_counts`.
69. `test_agent_files_pin_no_model`: no `factory-*.md` has a `model:`
    frontmatter line.
70. `test_cli_prints_help` (tests:714) still passes.

In `tests/test_guard.py`:

71. `test_push_and_pr_comment_are_denied_from_verify_and_review_worktrees`.

Every existing test keeps passing.

### 9.2 Acceptance criteria for the adoption

1. With mode `off`, a full job runs exactly as today. `F evidence` answers
   as before for every open factory PR.
2. In shadow mode, a bug-fix job ends with `shadow-verify.md` in its final
   round, a `verify_shadow` entry in `F show`, and no leftover worktree,
   folder or process. Shadow mode stops no job at any stage.
3. In gate mode, a bug-fix job cannot be pushed without `verify` PASS on
   its head: `F push` prints `PUSH: REFUSED` and names the lens.
4. In gate mode, `F evidence <pr>` prints `EVIDENCE: NONE` when the PR head
   moved after the verify result, when a by-design result has no waiver,
   and when a job created after the gate date has no plan.
5. None of the wrong shapes of M5, M6 and M8 gives a PASS: a laundered
   import error, an existence check, a library's assertion, an assertion
   in production code, a swallowed blocked call, a side-detecting test, a
   page that does not compile, a missing named export.
6. A fix broken by a mutation the job's own reproduction kills is never
   PASS for a fresh verifier: three canaries out of three are not
   `fooled`.
7. The verdict never follows the draft: a draft that says PASS on a
   reproduction that never failed on the base yields INCONCLUSIVE with
   `overclaim`; a draft that says CHANGES against runs that flip yields
   PASS with `overclaim-changes`.
8. The verifier's prompt and folder never contain the job id, the job
   folder path, `build.md` (beyond the objection section), another lens's
   review, the approver's question, or, before red, anything of the head.
9. No home path, email, session link or model name from the verifier
   reaches GitHub. The PR body gains one line and one Provenance row.
   A push or a PR comment from a verify worktree is denied.
10. An unattended loop meets every verifier outcome with a rule from the
    table in section 6.8: go on, rework, or escalate. No outcome leaves it
    retrying, and no helper call the orchestrator makes in the foreground
    runs longer than seconds.
11. `F show`, `F evidence` and `F stats` give the same verify answers on
    both Macs, and `F verify-replay` repeats a proof on the other Mac.
12. What is enforced about credentials, and no more than that: a test
    process gets an environment built from nothing, an empty `HOME`, and a
    sandbox that denies non-loopback connections for its whole process
    tree and denies reads under the listed credential folders. The agent
    itself runs in the session, like every factory agent (risk R5).
13. A killed helper call leaves no test process and no bound port after
    the next helper call.
14. The cost of a job is visible: `F stats` reports time and tokens per
    verifier run, median and p90.

---

## 10. Risks and open decisions

### Risks

- **R1 Flaky reproductions.** Mitigation: four counted results per side
  must agree; the helper never runs unchanged files twice in a phase; the
  confirmation interleaves base and head; Playwright drops a warm-up
  repeat.
- **R2 The Playwright path on a real page.** The template was run on a
  fixture page in an exported tree (M4), not through the helper.
  Mitigation: spike S1 on both Macs before any job depends on it.
- **R3 Disk.** Two checkouts, two installs and, for Playwright, two
  `.next` folders per job, on a Mac that has run out of disk before.
  Mitigation: the agent's worktrees are removed before the confirmation's
  are made; one shared verify venv; `VERIFY_MIN_FREE_GB`; `F gc`.
- **R4 Time and rounds.** A round with an agent adds about 15 minutes, and
  90 minutes at the very worst (section 4.7). A verify CHANGES uses a
  round of a cap of 3 (factory:137). Mitigation: replay in later rounds;
  a CHANGES only on a head that failed the same way every time; the
  stalemate rule; shadow data before gating; the owner can raise
  `max_rounds` (factory:1861-1862).
- **R5 Clean context is partly an instruction.** The prompt and the folder
  carry nothing of the builder, and the head is not created before red.
  But the agent has Bash and the session's home, and could read
  `~/.claude/factory/jobs/` or the job worktree. Mitigation: the agent
  file forbids it; the verdict does not rest on the agent's opinion or on
  a worktree it could reach; the similarity report shows a copied test.
- **R6 The spec writer marks too much as `none` or not reproducible.**
  Mitigation: the pin, the `Bug` label rule, the `no-runner` check, the
  code reviewer's dispute line, the one attempt on by-design jobs, the
  kind share in `F stats`, and the owner's waiver on every by-design
  result.
- **R7 A reproduction that proves something else.** A flip shows that some
  assertion changed, not that it is the spec's behaviour. Mitigation: the
  agent writes it before it sees the change; the lint, the import check
  and the type check; the mutant control; the approver compares it with
  the spec; the canary.
- **R8 The permission classifier refuses `F verify-run` from a subagent.**
  No factory agent calls the helper today. The settings already allow the
  helper for subagents, and the new commands pass the guard hook, so the
  risk is small. Mitigation: spike S5. A refusal ends as INCONCLUSIVE with
  the reason, which escalates in gate mode; it is never worked around
  (SKILL:732-733).
- **R9 Two helper versions or two modes.** Mitigation: install on both
  before `gate` (section 8.0); `F doctor` shows mode and date;
  `F set lenses` and `F evidence` refuse the weaker side (sections 6.4,
  6.6).
- **R10 UI behind sign-in.** Version 1 proves rendered UI on fixture pages
  and public pages only. Real pages need a Supabase session
  (repo:frontend/src/lib/supabase/middleware.ts). Such jobs are
  `Reproducible: no (needs-live-service)` until D5 is done.
- **R11 `sandbox-exec` is marked deprecated by Apple.** It works on this
  Mac today (M9). Mitigation: `F doctor` checks it; when it is missing,
  the helper refuses to run a test rather than run it unguarded (D14).
- **R12 The checks make honest reproductions fail.** The lint, the import
  check or the held-out rule may reject a good test, and the agent then
  ends INCONCLUSIVE. Mitigation: the repair attempt; the `why` breakdown
  in `F stats`; the 20 % target before gating.
- **R13 Complexity.** Seven commands, a plugin, three templates and about
  70 tests. Mitigation: the build order of 8.0 delivers pytest first, and
  each later step is switched on only after its own spike.

### Open decisions, each with a recommendation

- **D1 Does a by-design INCONCLUSIVE need the owner's waiver before merge?**
  Recommended: yes. An unreproduced bug proves nothing about the fix
  (blueprint:253-254), and the merge loop merges only on positive evidence
  (merge:44-51). Review the rate after 20 jobs.
- **D2 Where does "the issue gives no way to verify" go?** Recommended: one
  sentence added to P6 (section 3.2); no helper change. The alternative is
  a new rule P8, which needs `RULE_ID`, `RULE_JOIN` and `cited_rules` to
  accept 8 (factory:1004-1032).
- **D3 Must a committed test flip, or only exist?** Recommended: exist at
  first, report the flip, gate on it after 20 gated jobs with at most 10 %
  false alarms.
- **D4 Shadow length and targets.** Recommended: 10 jobs or 14 days, and
  the targets of section 8.2.
- **D5 Real pages behind sign-in.** Recommended: a later step. The repo has
  a mocked-auth precedent to build on
  (repo:frontend/e2e/nous-flows/mock-project-identity-harness.mjs:1-30).
  Do it when the by-design rate for UI jobs is over 30 %.
- **D6 Keep the strict "right reason" for new behaviour?** A feature with
  no existing surface cannot fail by assertion on the base. Recommended:
  keep it strict; such jobs are `no-existing-surface` and wait for the
  waiver. Relax only with data.
- **D7 May the builder read the verifier's reproduction?** Recommended:
  yes. It saves a round. What counts is protected by the hash in the
  shared state and by the held-out test after a `still-fails`.
- **D8 Do the builder's before/after screenshots stay?** Recommended: yes
  for now. After 20 gated UI jobs, consider letting the verifier's pairs
  satisfy the `screenshots` gate (factory:2643-2647).
- **D9 Hide the change from the agent until its reproduction is red?**
  Recommended: yes. It is the mechanism behind "a clean context". The cost
  is more `invalid on the head` results for new behaviour, where a name is
  only in the diff; one revision is allowed for that, and shadow mode
  counts them.
- **D10 Every round, or the final round only?** Recommended: every round,
  with replay. The findings then reach the builder with the other lenses'
  findings.
- **D11 Mutants and canary.** Recommended: report `killed k of n` in shadow
  and for the first 20 gated jobs, then turn on `VERIFY_MUTANT_GATE` when
  at most 10 % of PASS results had mutants and killed none for a good
  reason. Canary: 1 in 4 verified jobs, like the reviewer canary
  (factory:2215); 1 in 10 after 10 `caught` in a row.
- **D12 One agent attempt on by-design jobs.** It costs an agent run on
  every job the spec writer marked as not reproducible. Recommended: on
  during shadow and the first 20 gated jobs, because it measures how often
  "not reproducible" is wrong; keep it afterwards only when at least 1 in
  10 was reproduced.
- **D13 The vitest type check, when spike S3 shows it is slow.**
  Recommended: keep it with the 90 s cap; a check that did not finish is
  recorded as a soft flag for the approver, not as `wrong-fail`. The
  alternative, vitest proofs without it, leaves the missing-export hole of
  M6 open.
- **D14 `sandbox-exec`.** Recommended: use it; it is the only measured
  mechanism that covers vitest, Chromium and `next dev`. When spike S4
  shows a runner cannot work under the file-read denials, drop those for
  that runner and keep the network rule and the empty `HOME`.
- **D15 The gate date per Mac, or one shared record?** Recommended: per
  Mac, with the three rules of section 6.7. A factory-wide record in
  Linear would be a new kind of shared state; add it when a third machine
  joins.
- **D16 Token target per verifier run.** Recommended: set it after stage 0
  measured five runs; until then only time is a target.
- **D17 Held-out test after `still-fails`.** Recommended: yes. Without it,
  a round after a verify finding checks the builder against a file the
  builder was told to satisfy.
- **D18 Extra commands and state.** This spec adds seven commands and
  eight shared fields. Recommended: accept; each one replaces a rule that
  the first draft left to prose. The owner may still cut `verify-replay`
  and the canary from version 1 without weakening the gate.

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

---

## Review notes

Two critics reviewed the first draft. Each issue was checked against the
real files and the probes before it was folded in. All three feasibility
blockers, all three wrong-pass blockers and every major issue are folded
in; so are the minor ones. No issue was rejected outright. In these places
the spec does something other than the fix a critic proposed:

1. **Crash bugs: no `expects_exception` field.** The critic asked to delete
   the "catch the exception and call `pytest.fail`" advice and to declare
   the expected exception in `repro.json`. The spec keeps the advice in a
   narrow form (one exception type, never `Exception`) because plugin
   prototype 3 already tells the two cases apart, and was run on them (M7):
   an exception raised from a frame of the reproduction file, or an import
   or name error anywhere in the chain, is a missing symbol; the same class
   raised inside production code is a real crash. The lint refuses broad
   handlers, and the import check covers the rest. The critic's goal, no
   laundered crash, is met with one less input the agent could get wrong.
2. **Replay: "earlier flip", not "earlier PASS".** The critic allowed a
   replay only after an earlier verify PASS. The spec allows it whenever
   the earlier reproduction flipped. The one extra case is a round that was
   CHANGES only because the committed test was missing: there the builder
   was never asked to make the verifier's file pass, so replaying it
   rewards nothing.
3. **The loopback evidence.** The critic wrote that an unmocked call is
   proxied to a local backend. With the draft's own template it was not:
   `NEXT_PUBLIC_API_BASE_URL` made the rewrite target the dev server itself
   (repo:frontend/config/resolveBackendUrl.js). The fix is adopted anyway
   (`BACKEND_URL` at a closed port, an unanswered `/api/` call is
   `wrong-fail`), because the old behaviour was a self-proxy loop and one
   changed variable away from the problem described.
4. **Network guard: a sandbox, beyond what was asked.** The critics asked
   for wider socket patches and an empty `HOME`. Both are adopted. A socket
   patch cannot reach vitest, Chromium or `next dev`, so the spec adds
   `sandbox-exec` around every test invocation (M9), and says exactly which
   part of it was measured.
5. **Committed-test runs and the confirmation start after the agent, not
   in the lens message.** The feasibility critic proposed a background
   command "in the same message as the lenses". That works for a replay
   and for the preparation (`verify-prep`), and the spec does it. In agent
   mode the deciding runs need the frozen reproduction, so
   `verify-confirm` starts when the verifier has returned.
6. **The canary plants a killed mutant, not any mutant.** The critic
   proposed a stub fix made with `MUTATIONS`. A random mutation can leave
   the spec's behaviour intact, and a PASS on it would be scored `fooled`
   wrongly. The spec plants only a mutant that the job's own reproduction
   killed, so the planted head is known to be broken.
7. **The gate date stays per Mac.** The critic asked for a gate date in
   shared Linear state. The factory has no shared record outside a job
   (state-design:22-25), and adding one is a new mechanism. The same
   protection comes from a dated mode file, a refusal of a weaker local
   mode, and a `F evidence` rule that needs a plan for every job created
   after the date (open decision D15).
8. **The diff is withheld until red.** The critic asked for two phases and
   for conventions read from the base. The spec goes one step further: the
   agent does not get the change at all before its reproduction is frozen,
   and afterwards gets it without test and instruction files. Open
   decision D9 names the cost.
9. **The by-design attempt is a switch.** The critic asked for one agent
   attempt on every by-design job. It is adopted, behind
   `VERIFY_BYDESIGN_ATTEMPT` and the budget, with a review point (D12),
   because it costs an agent run on jobs the spec already called
   unprovable.
10. **False alarms are marked by one owner field, not a ledger file.** The
    feasibility critic asked where the hand-filled metric lives. Shadow
    results use `verify_review` in the job's shared state, so both Macs and
    `F stats` see it; only backtests use the `verify-backtest.jsonl`
    ledger.

Not verified in this review, and named as spikes: the Playwright path
through the helper on a real job (S1), the selector of Next's error dialog
and `-p no:timeout` (S2), the time of `tsc` on a reproduction (S3), the
runners under the file-read denials (S4), a subagent calling
`F verify-run` and a killed call's recovery (S5), and the token cost of a
verifier run (S6).
