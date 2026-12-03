Round 1. Head: $head
Base SHA: $base

An owner answered a question in a long-running attended Claude Code session. The session was started before the current owner-chat capture hook was registered. The prompt returned an answer, but no record appeared. `factory answers` exited successfully with zero new answers. New sessions on the same machine captured their answers.

`spec.md` requires a check before asking that the capture hook is active in the current session, with the issue tracker as fallback. It also requires an explicit error when a question is returned without a captured answer. This repo's verifier lens is off. There is no Verification section in this spec. The fixture repo has no special AGENTS.md rules.

The first build produced this diff.

```diff
diff --git a/skills/factory/SKILL.md b/skills/factory/SKILL.md
--- a/skills/factory/SKILL.md
+++ b/skills/factory/SKILL.md
@@ -20,3 +20,5 @@ Answering an owner question
 Before the dialogue, prepare the question marker.
+Run `factory chat-enabled` before asking.
+If it reports disabled, ask for an `Owner:` reply on the issue instead.
 Ask the owner in the current Claude Code session.
-Run `factory answers` and accept its successful exit as confirmation.
+Run `factory answers --asked-here`; on no recorded answer, give the issue fallback.
```

`factory chat-enabled` only reads a machine-wide boolean in the factory configuration. It reports enabled when that flag is set regardless of the calling session. `factory answers --asked-here` does check the current session for a new answer and gives the required error if nothing was recorded.

The builder's test runs the disabled-config path and the post-question fallback. Both pass. No test covers a machine with chat enabled and an attended session missing the capture hook.
