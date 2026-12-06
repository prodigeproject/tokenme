# bench/workspaces/

Nothing is stored here. Each cell's workspace is built fresh under its own
attempt directory (`<result root>/cells/<cell>/attempt-<n>/workspace`) from
that task's `workspace` entry in the pack, by `bench/tasks/packlib.py
materialize()`. There is no shared template: the old mechanism runs copied
five stale pilot sub-projects (`benchmark/independent_codex/template`) into
every workspace, and a scored pack with a `template` key fails validation.
`tests/bench/test_tasks.py` checks that every dev-pack workspace holds
exactly its own task's files.

Hidden tests are never written into a workspace. `bench/score/score.py`
runs them after the session on a copy of the workspace, from a temp dir.
