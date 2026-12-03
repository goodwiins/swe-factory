# SWE Factory guard timing experiment

This standalone macOS experiment used revision `533290de32e67495e02337fd29787b9b7662ddde`. The Rust binary is built locally for the benchmark. The plugin keeps using its Python hooks.

The prototype handles one ordinary Linear save-comment case. It requires valid JSON, the exact Linear tool name, and an ASCII body starting with an ASCII letter other than O/o. The Python guard performs all other decisions, including handling owner-prefixed comments and diff tools. A change to the Python policy would require reviewing this fast path.

This binary is for benchmarking only. If the plugin root is missing on a fallback request, it exits 1 without a deny decision. That error can allow a request the installed guard would block.

## Repeat

Point the benchmark at an export of the measured revision. From `experiments/guard-timing` on macOS with Rust installed:

```sh
plugin=$(mktemp -d)
git -C ../.. archive 533290de32e67495e02337fd29787b9b7662ddde hooks/hooks.json payload/factory/bin/gh-guard payload/factory/bin/linear-guard | tar xf - -C "$plugin"
export CLAUDE_PLUGIN_ROOT="$plugin"
cargo build --release --locked
python3 check.py
python3 bench.py
```

On one arm64 Mac, 101 fixture events matched Python on exit code, stdout and stderr. The benchmark ran independent processes through /bin/sh with an isolated HOME and synthetic events. Each case had one warm-up and 60 interleaved measurements. The deployed hook command came from hooks/hooks.json. No Claude session or remote API was used in the timing.

| Case | Python median / p95 | Prototype median / p95 |
| --- | --- | --- |
| Bash pwd | 87.84 / 98.54 ms | unimplemented |
| Ordinary Linear comment | 61.14 / 69.29 ms | 7.15 / 8.36 ms |
| Blocked Linear merge_diff event | 61.48 / 71.10 ms | 63.17 / 69.29 ms |

These results measure invocation latency. They do not establish real session frequency or production policy equivalence.

## Count session guard opportunities

Select one Claude Code project transcript directory and run the offline analyzer:

```sh
/usr/bin/python3 -B session_frequency.py --project-dir "$project_dir"
/usr/bin/python3 -B -m unittest -v test_session_frequency
```

The default report covers direct regular JSONL files in the selected project. Add `--include-subagents` to include `<parent>/subagents/agent-*.jsonl` for each discovered parent. Both modes skip legacy top-level `agent-*.jsonl` files. Parentless agent files are outside this sample. Counts use assistant tool requests. Root files have precedence over children when a nonempty tool ID repeats, and the first occurrence wins in sorted file order within each group. Requests with missing IDs count individually. The `by_scope` section separates root and child totals. Per-session statistics group children with their parent and include zero-use parents.

The analyzer emits fixed category names and aggregate counts. Bash categories describe shell syntax approximately. Compound operators, newlines and redirections take precedence over command names. Wrappers are not unwrapped. Quoted standalone punctuation can also fall into the compound bucket. These categories do not determine guard policy.

## Reproduce the Bash and parity measurements

Use the pinned plugin export and release build described above. Run:

```sh
python3 check.py
python3 bench_bash.py
python3 session_frequency.py --project-dir "$project_dir" --include-subagents
```

The parity check uses a marker script in a temporary plugin root to observe when the compiled binary delegates to Python. It compares that observation with the analyzer prediction, in addition to comparing end-to-end decisions with the real Python guard. The Bash benchmark feeds synthetic event JSON through the shipped hook command in an empty working directory with a temporary home. It never executes the sampled Bash command. After one warmup per case it randomizes 60 measured rounds. Controls time the shell alone and the same shell launching isolated system Python. See [RESULTS.md](RESULTS.md) for the timing table, estimate and decision.
