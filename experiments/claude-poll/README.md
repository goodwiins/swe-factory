# Claude loop performance

## What the sessions showed

On December 20, 2026, the offline trace matched 2,468 direct helper requests
with results in 86 parent and two child transcript files. The archive spans
multiple installed versions. It cannot establish how long a new version
will take to finish a job.

| Direct command | Timed requests | Median | p95 |
| --- | ---: | ---: | ---: |
| active | 476 | 1.83 s | 3.89 s |
| waiting | 447 | 1.14 s | 8.38 s |
| slot | 344 | 3.58 s | 5.16 s |
| chat-pending | 334 | 3.72 s | 5.69 s |
| claimable | 263 | 5.14 s | 11.50 s |

Of 360 complete plain waiting reports, 278 repeated the previous report
in the same file. Those repetitions accounted for 1,612,854 of 2,076,958 bytes.
The loop can now send the previous digest token with each poll. A fresh
question can have identical text, so the helper also checks its recorded
scope. The repeat count is an upper bound on how often that response can
shrink.

In 47 sequences, the next tool request after an admitted parallel slot with
no wake was a separate chat scan. Both fetched every profile. The new
`--with-pending` path uses one inventory for those two reads. A wake, a
missing field or a cache-only slot still requires a separate scan.
Only the answer collector can verify a decision. Slot admission, lease
acquisition and merge gates retain their own checks.

The trace also checked 958 child files under the matching parents. It found
40 foreground commands that slept for at least 30 seconds on their own or
before a single `tail` or `cat` command. Median request-to-result time was
178.3 seconds. These are candidates for improvement. A check can still be
running during a sleep, and the trace cannot establish when it finished.
Builders and spec writers now run blocking checks in the foreground and use
the original task's completion notification when available. The exit status
still determines the result.

### Run the trace

From the checkout, select a local Claude projects directory explicitly.

```sh
/usr/bin/python3 -I evals/claude_trace.py ~/.claude/projects --include-subagents
```

The script reads saved JSONL, matches tool IDs and prints aggregate counts and
request-to-result times. It does not run the commands or print transcript
content, filenames, identifiers or hash values. It recognizes the listed
helper commands at the standard path with simple arguments. It excludes
pipelines, shell loops and explicit background calls. Nonzero results are
included because an empty queue can return 1. Durations include queueing,
hooks and remote services and may overlap. Do not sum them as work time.
On a later run, look for `slot_with_pending`, `conditional_reports`,
`conditional_bytes` and `unchanged_reports` to check adoption. Compare
`child_waits` separately against `child_files_scanned` for similar workloads.
These waits are excluded from the helper counts. Zero counters may be absent.

## Reproduce the isolated comparison

Use the trusted baseline commit in this repository. The benchmark imports
both helpers in a temporary home with 115 synthetic jobs, 25 of them waiting
for a person. It supplies a fixed GitHub response and compares outputs across
30 alternating pairs. The first pass supplies decoded job documents. The
second includes the Linear reader, JSON decoding and attachment validation
for two profiles of 90 and 25 jobs. Use `--cold` separately to include process
startup and loading the helper from source. All runs exclude network time,
model generation and deployment.

```sh
baseline=$(mktemp -d)
git archive 06695f1 payload/factory/bin payload/factory/repos payload/factory/lib | tar -xf - -C "$baseline"
/usr/bin/python3 -IB experiments/claude-poll/bench.py "$baseline"
/usr/bin/python3 -IB experiments/claude-poll/bench.py "$baseline" --cold
```

The December 20 run measured these local medians **including decoding and
validation** on macOS with Python 3.9.6. The PR evidence fixture stops at
an owner hold. Speed varies by machine, cache state and job mix.

| Work | Baseline | Candidate | Speedup |
| --- | ---: | ---: | ---: |
| PR checks | 15.68 ms | 0.84 ms | 18.6× |
| Held PR evidence | 14.46 ms | 0.96 ms | 15.0× |
| Job list without active leases | 15.40 ms | 0.93 ms | 16.5× |
| Pending chat | 16.05 ms | 4.25 ms | 3.8× |
| Full waiting report | 18.18 ms | 5.89 ms | 3.1× |
| Slot and pending chat | 30.70 ms | 15.52 ms | 2.0× |

The combined scan made one simulated Linear request, down from four. Longer
inventories still page independently. With already decoded documents, PR
check processing took 0.047 ms versus 15.365 ms (324.5×), mainly because
it stopped opening every local job cache. An unchanged response fell from
3,936 to 33 bytes (119.3×). The first and changed reports still carry the
whole digest plus a token. These ratios apply only to those specific costs.

## What a new process costs

The fresh-process run started Python for each invocation, with the same fake
services and temporary jobs. Across 15 alternating pairs the combined scan
took **314 ms instead of 637 ms** (2.03×). A single PR check took **295 ms
instead of 304 ms** (1.03×). The combined scan removes an entire invocation.
A single PR check still loads the helper. The result includes the small
fixture setup inside each process and excludes the Claude hooks.

In a second in-process run the PR check sped up 14.5× with decoding and
181× with decoded documents. Whole-job throughput is unmeasured. For a
rollout comparison, track fresh-process latency and total time from claim
to draft PR separately, with comparable work, review counts and wait states.

## Compare completed worker calls after a rollout

Choose a saved Claude projects tree from one Mac. Use the verified installation
window for one release, excluding the upgrade itself. Repeat for a comparable
window on that Mac with the same slot count and similar work. The version is
an operator-supplied label. Use `mixed` for a format check across releases.

```sh
/usr/bin/python3 -IB evals/claude_rollout.py ~/.claude/projects \
  --start 2026-12-20T17:11:57Z --end 2026-12-20T20:22:56Z --version 0.2.172
```

Times need a timezone. The end is exclusive. This offline reader prints only
aggregates. Keep the source JSONL local. It skips parent sessions with earlier
observed tool activity. Session creation and the loaded plugin version cannot
be verified from these blocks alone.

* **Elapsed time.** Match direct foreground Bash calls to their results by tool
  ID. Start at the successful `F claim` reply for the job with lease `mine`.
  The parallel log's `claim` means file reservation and uses a different clock.
  End at the plain new `F pr-create` receipt for that job. This includes
  confirmation after GitHub creation. Recovery and adoption print additional
  text and cannot establish creation time. Require a single observed claim
  and draft in one parent and one job with the same explicit repository
  prefix or with neither command specifying one. Check the excluded and unmatched
  counts before interpreting any difference. Missing receipts can reflect
  unsupported shell syntax, truncated logs or the end of the window.
* **Polling and waits.** Within each pair, count repeat invocations of the
  identical direct inventory command and bytes of recorded responses, including
  nonzero exits such as an empty queue. Commands are proxies for reads. A
  single command may use cached data or make several network requests. Count
  long foreground sleeps in saved child files using the trace rules above.
  Pairs lacking child files stay out of that distribution. Slot go and no-go
  counts cover the window and can include repeated checks of the same work.
* **Builder checks.** Count direct foreground `factory-related-tests --check`
  results separately in parents and saved `subagents/agent-*.jsonl` children.
  A child can supply a check even without a saved parent or a claim and draft
  pair. The reader checks each file for earlier tool activity and counts a
  tool ID at most once across files. Staged checks, shell wrappers, quoted
  paths and explicit background requests are outside this sample.
  Only a four-line fresh green receipt with clean lint contributes wall time.
  Count skipped, reused, failed or invalid, pre-window and other results
  separately. Requests missing an in-window result have their own count.
  The wall interval includes queueing, hooks and lock time. Summarize reported
  rounded hook waits for qualifying checks separately. A missing wait leaves
  the value unknown. The summary cannot identify a full backend run or prove
  870 seconds of test execution. Model and service times are also unobserved.

Each distribution reports its own sample count, median and nearest-rank p95.
An empty sample yields null timings. A zero count can be absent from `counts`.

### Mac mini archive check, December 22, 2026

The two December 20 UTC windows below use the rollout record in
[GOO-1140](https://linear.app/goodwiinz/issue/GOO-1140). All successful
claims in these windows lacked a matching new draft receipt.

| Declared release | Start | End (exclusive) | Successful claims | Matched drafts |
| --- | --- | --- | ---: | ---: |
| 0.2.170 | 08:21:22 | 17:09:40 | 3 | 0 |
| 0.2.172 | 17:11:57 | 20:22:56 | 1 | 0 |

From December 20 at 20:22:56 to December 22 at 10:00:00 UTC, later releases
combined had three successful claims, zero matched drafts, four slot go and
three no-go responses.

The separate [GOO-1141](https://linear.app/goodwiinz/issue/GOO-1141) builder
check used only files last modified from December 20 at 08:21:22 up to
December 22 at 10:00:00 UTC. This additional archive filter excludes files
updated later, even when some of their records fall inside a window.
All ten direct standalone results in these windows came from saved children.

| Declared release | Results | Fresh green | Excluded results |
| --- | ---: | ---: | --- |
| 0.2.170 | 3 | 1 (19.724 s) | 2 skipped |
| 0.2.172 | 1 | 0 | 1 failed |
| Later releases combined | 6 | 0 | 2 skipped, 1 reused, 3 other |

The only qualifying call predates the upgrade and reported no hook wait
duration. The records cannot establish a speedup, a delivery regression or
the full backend deadline outcome.

As a format check, the mixed archive from December 6 at 00:00:00 to December
20 at 08:21:22 UTC contained seven direct new draft receipts. Five jobs had
repeated claims or draft receipts. The other two pairs had median 785 seconds
and p95 1,016 seconds. Neither showed repeated direct inventory commands or
long foreground child sleeps. This small mixed sample is unsuitable as a
release baseline.
