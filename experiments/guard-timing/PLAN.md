# Measure guard frequency before choosing a Rust target

1. Use the plugin hook matchers at revision `533290d` and the Rust prototype's exact ASCII comment rule. Scope the initial study to top-level sessions from one explicitly selected SWE Factory project, with an opt-in breakdown for associated subagent transcripts.
2. Stream local JSONL files, identify assistant tool calls, and count each nonempty tool-use ID once per project, taking root files first. Report aggregate counts, missing or malformed records, and per-session distributions that include sessions with zero matches. Keep commands, comment bodies, paths and session identifiers out of the report.
3. Check the analyzer against synthetic cases for replayed IDs, multiple tools in one message, name lookalikes, malformed records, and Unicode or O-prefixed comment bodies. Compare the eligibility predicate with the compiled prototype.
4. Apply the benchmark's per-call timing difference to eligible calls. Use this as a projection. Actual installed-hook frequency, elapsed guard time, and end-to-end session latency require direct measurement.

## Initial decision

The sample contained 395 Bash calls across 13 top-level sessions and three eligible Linear comments in one session. Applying the 53.99 ms median difference projects about 162 ms of Linear savings across the sample. Keep the shipped Python guards. If optimization continues, measure the Bash guard over a representative mix of commands before choosing a fast path.
