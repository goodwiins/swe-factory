# Guard measurement results

**Decision: keep the Python guards and defer a Rust Bash prototype.** The model puts all Bash guard time beyond the shell at 3.16 seconds per parent on average. That is the hypothetical saving if a replacement did zero work under the same conditions. No native Bash implementation was timed. Most recorded requests involve compound syntax, where a second implementation would have to preserve the guard's parsing and decisions.

## Observed scope

Thirteen parent transcripts and seven associated subagent transcripts contained 508 Bash requests (395 parent, 113 subagent). All three Linear requests came from one parent and met the Linear fast-path rule. With subagent activity grouped under its parent, the median Bash count was 32 and the maximum 133. No missing IDs, duplicates or parse errors were reported. The lexical mix was 470 compound, 10 read-like, 28 other, and zero standalone Git or missing commands. Denied outcomes cannot be inferred from that mix.

## Benchmark

Apple Silicon, pinned SWE Factory revision `533290d`, 60 randomized rounds after one warmup per case. Synthetic event strings went through the shipped Bash hook using a temporary home and an empty working directory. Each invocation checked the expected decision and the absence of an internal guard error. The deny check required the reason for rejecting the named destination branch.

| Case | Median ms | p95 ms |
| --- | ---: | ---: |
| Simple read | 86.97 | 97.62 |
| Git status | 85.81 | 97.19 |
| Compound read and Git status | 85.93 | 100.34 |
| Python version command | 85.99 | 94.52 |
| Denied push to a factory ref | 97.59 | 119.88 |
| Shell alone | 5.05 | 5.69 |
| Shell launching empty Python | 30.66 | 35.47 |

## Estimates and limitations

Weighting one synthetic median per nonempty lexical category gives **43.66 seconds** across the sample, or **3.36 seconds per parent on average**. The denied case is a separate measurement. A short compound command serves as a proxy for 470 diverse requests. The benchmark excludes populated repository and job state, concurrent tool requests, and external lookups that can affect real runtime.

The incremental empty-Python launch cost (shell + Python minus shell alone) was **25.61 ms**, projecting to **1.00 seconds per parent**, about 30% of modeled hook time. This is a startup component, not a guaranteed saving. The earlier Linear prototype projects to about 0.16 seconds of savings across the whole sample. None of these figures measures user-visible session latency.

## Review and reproducibility

Claude Opus reviewed the source, fixtures and aggregate results. Following review, the command classifier adopted the guard's hash-character handling, the benchmark checks internal error logging and the specific deny reason, and the deduplication description and savings estimate were clarified. The experimental Linear binary was checked against the shipped guard under valid installation conditions. Its missing-runtime and child-process error handling requires separate hardening before any deployment.

See [aggregate counts](results/frequency.json), [raw benchmark summaries](results/bash-timing.json), and [reproduction instructions](README.md).
