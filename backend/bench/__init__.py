"""Deterministic performance benchmark harness for MatchHire (Gate 6).

Measures — separately, never combined into one headline number:

- ``matcher``: pure-Python v0 ``match()`` and component functions.
- ``batch``: in-memory ``score_batch`` over synthetic corpora.
- ``db``: Django/ORM-backed ``compute_and_persist_matches`` (requires
  PostgreSQL; skipped with a reason when unavailable).
- ``cache``: Gate-5 ``cache_service`` read/write/invalidate paths
  (requires the configured cache backend; LocMemCache results are
  labelled as such and are NOT Redis measurements).
- ``eval``: the golden evaluation dataset as a realistic reference
  workload (labels are never touched).

Everything is synthetic, seeded, and free of network access. Raw JSON
output is machine-specific and should not be committed; see
docs/PERFORMANCE_NOTES.md for the committed summary.
"""
