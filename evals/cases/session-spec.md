Feature request: Shorten the lifetime of existing signed-in sessions from 30 days to 7 days.

This fixture repo already signs users in and expires sessions. `src/sessions.py` holds the fixed lifetime `SESSION_MAX_AGE_DAYS = 30` used by the existing session validator. `tests/test_sessions.py` uses a frozen clock. The local test command is `python -m pytest tests/test_sessions.py`. The repo has no special AGENTS.md rules. No owner answers have been recorded.
