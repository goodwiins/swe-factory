Round 1. Head: $head
Base SHA: $base

The fixture repo has no special AGENTS.md rules. `spec.md` requires `rank_results` to keep input order for tied scores. It must still sort descending, preserve all rows, and avoid mutating the input. Its verification plan is a pytest regression test on `rank_results` with tied scores on base and head.

The staged diff is complete.

```diff
diff --git a/src/results.py b/src/results.py
--- a/src/results.py
+++ b/src/results.py
@@ -1,2 +1,2 @@
 def rank_results(rows):
-    return sorted(rows, key=lambda row: (row['score'], row['id']), reverse=True)
+    return $replacement
diff --git a/tests/test_results.py b/tests/test_results.py
--- a/tests/test_results.py
+++ b/tests/test_results.py
@@ -6,0 +7,7 @@
+
+
+def test_rank_results_preserves_input_order_for_ties():
+    rows = [{'id': 'alpha', 'score': 4}, {'id': 'zeta', 'score': 4}, {'id': 'top', 'score': 9}]
+    original = list(rows)
+    assert [row['id'] for row in rank_results(rows)] == ['top', 'alpha', 'zeta']
+    assert rows == original
```

The existing test checks descending order using scores 1 and 5. `python -m pytest tests/test_results.py` reports `2 passed` on the supplied head. The new test failed on base with observed order `['top', 'zeta', 'alpha']`.
