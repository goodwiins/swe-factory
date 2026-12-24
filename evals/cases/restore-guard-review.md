Round 1. Head: $head
Base SHA: $base

The fixture repo has no special AGENTS.md rules. A restore loads a dump only into an empty PostgreSQL database. `src/restore.py` runs the query from `user_schemas_query()` and refuses the load when it returns any row. A load into a database that holds user data overwrites that data. A separate check, outside this change, refuses a database with tables in `public`.

`spec.md` requires the check to ignore the temporary schemas PostgreSQL creates by itself, `pg_temp_<n>` and `pg_toast_temp_<n>`. Every schema a user can create must still block the load. PostgreSQL reserves names that begin with `pg_` for itself, so a user cannot create one. The verification plan is a pytest regression test on `user_schemas_query` that runs on base and head against a real PostgreSQL 16.

The staged diff is complete.

```diff
diff --git a/src/restore_guard.py b/src/restore_guard.py
--- a/src/restore_guard.py
+++ b/src/restore_guard.py
@@ -1,5 +1,6 @@
 def user_schemas_query():
     return (
         "SELECT nspname FROM pg_namespace "
         "WHERE nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema', 'public')"
+        $condition
     )
diff --git a/tests/test_restore_guard.py b/tests/test_restore_guard.py
--- a/tests/test_restore_guard.py
+++ b/tests/test_restore_guard.py
@@ -9,0 +10,8 @@
+
+
+def test_server_temporary_schemas_do_not_block_a_restore(database):
+    database.execute("CREATE TEMP TABLE t (id int)")
+    assert database.fetch(user_schemas_query()) == []
+    for name in $user_schemas:
+        database.execute(f"CREATE SCHEMA {name}")
+        assert (name,) in database.fetch(user_schemas_query())
```

The existing test checks that a fresh database returns no rows and that a schema named `app` is returned. `python -m pytest tests/test_restore_guard.py` reports `2 passed` on the supplied head. The new test failed on base because the query returned `pg_temp_3` and `pg_toast_temp_3`.
