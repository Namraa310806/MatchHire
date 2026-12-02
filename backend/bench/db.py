"""Suite C — database-backed scoring benchmarks.

Times the real ORM path: ``compute_and_persist_matches`` (locks,
fingerprinting, scoring, MatchScore upsert, post-commit cache
population) and ``score_candidate_for_jobs`` (compute only, no writes).

Requires PostgreSQL. If the configured database is not PostgreSQL the
suite reports ``skipped`` results rather than substituting SQLite.

Each size gets a fresh fixture; fixtures are deleted after their
benchmarks complete, so no benchmark data persists. Because
``compute_and_persist_matches`` upserts by (candidate, job), the first
warmup run performs INSERTs and measured iterations perform UPDATEs —
both are the real production path; this is documented in the result
notes.
"""

from django.db import connection
from django.test.utils import CaptureQueriesContext

from api.matching_service import (
    compute_and_persist_matches,
    score_candidate_for_jobs,
)
from bench.djfixtures import DbFixture, build_fixture, cleanup_fixture
from bench.runner import Benchmark, run_benchmark, skipped_result
from bench.workloads import BATCH_SIZE_PRESETS

# DB benchmark sizes: 10/100/1000 always; 5000 only when practical —
# the fingerprint re-reads JobSkill rows per job (see PERFORMANCE_NOTES).
DB_SIZES = ["small", "medium", "large", "stress"]
SCORE_ONLY_ITERATIONS = {10: 30, 100: 20, 1000: 8, 5000: 3}
PERSIST_ITERATIONS = {10: 10, 100: 8, 1000: 4, 5000: 2}
PERSIST_WARMUP = {10: 2, 100: 1, 1000: 1, 5000: 1}


def _db_is_postgresql() -> bool:
    return bool(connection.vendor == "postgresql")


def _db_engine_info() -> dict:
    with connection.cursor() as cur:
        cur.execute("SELECT version()")
        version = cur.fetchone()[0]
    return {
        "engine": connection.vendor,
        "version": version,
        "host": connection.settings_dict.get("HOST", ""),
        "name": connection.settings_dict.get("NAME", ""),
    }


def _count_queries(fn) -> tuple[object, int]:
    """Run ``fn`` once under CaptureQueriesContext; return (result, n).

    Django's default query log caps at 9000 entries; the 5000-job
    workload exceeds that, so the limit is raised for this process.
    """
    from collections import deque

    connection.queries_limit = 10**9
    connection.queries_log = deque(maxlen=10**9)
    with CaptureQueriesContext(connection) as ctx:
        result = fn()
    return result, len(ctx.captured_queries)


def db_benchmarks() -> list[dict]:
    """Run DB benchmarks, returning result dicts (or skipped records).

    Benchmarks execute while their fixture is alive; cleanup happens
    before this function returns, so no benchmark data persists.
    """
    if not _db_is_postgresql():
        reason = (
            f"database engine is {connection.vendor!r}, not postgresql; "
            "SQLite/locmem substitutions are not equivalent and are "
            "not reported as such"
        )
        return [
            skipped_result(f"db.{kind}.{size}", "db", reason)
            for kind in ("compute_and_persist", "score_only")
            for size in DB_SIZES
        ]

    engine_info = _db_engine_info()
    results_meta = {"db_engine": engine_info}
    results: list[dict] = []
    fixtures: list[DbFixture] = []

    try:
        for size_name in DB_SIZES:
            preset = BATCH_SIZE_PRESETS[size_name]
            n = preset.n_jobs
            fixture = build_fixture(preset)
            fixtures.append(fixture)
            profile_id = fixture.profile.id
            comparisons = n

            # Untimed query-count probe on the compute-only path.
            _, q_score = _count_queries(
                lambda p=fixture.profile: score_candidate_for_jobs(p)
            )
            # Untimed probe for the full persist path (this run also
            # populates MatchScore rows the timed iterations will update).
            _, q_persist = _count_queries(
                lambda pid=profile_id: compute_and_persist_matches(pid)
            )

            def score_only(profile=fixture.profile):
                return score_candidate_for_jobs(profile)

            def persist(pid=profile_id):
                return compute_and_persist_matches(pid)

            def make_bench(
                name,
                description,
                fn,
                warmup,
                iters,
                queries,
                notes,
                *,
                _n=comparisons,
                _seed=preset.seed,
                _njobs=n,
            ):
                return Benchmark(
                    name=name,
                    suite="db",
                    description=description,
                    fn=fn,
                    warmup=warmup,
                    iterations=iters,
                    work_per_iteration=_n,
                    work_unit="jobs_scored",
                    config={
                        "seed": _seed,
                        "n_jobs": _njobs,
                        "queries_per_run": queries,
                        **results_meta,
                    },
                    notes=notes,
                )

            results.append(
                run_benchmark(
                    make_bench(
                        name=f"db.score_candidate_for_jobs.{size_name}",
                        description=(
                            "ORM load + corpus vectorizer fit + batch "
                            "score for one candidate; NO persistence, "
                            "NO locks"
                        ),
                        fn=score_only,
                        warmup=1,
                        iters=SCORE_ONLY_ITERATIONS.get(n, 3),
                        queries=q_score,
                        notes=(
                            "Includes per-job JobSkill queries inside "
                            "job_input_for and fingerprint helpers — "
                            "see query count",
                        ),
                    )
                ).to_dict()
            )
            results.append(
                run_benchmark(
                    make_bench(
                        name=f"db.compute_and_persist_matches.{size_name}",
                        description=(
                            "Full Gate-4 run: profile+job row locks, "
                            "fingerprint validation, scoring, MatchScore "
                            "bulk upsert, stale-row delete, epoch "
                            "advance, post-commit cache population"
                        ),
                        fn=persist,
                        warmup=PERSIST_WARMUP.get(n, 1),
                        iters=PERSIST_ITERATIONS.get(n, 2),
                        queries=q_persist,
                        notes=(
                            "Measured iterations UPDATE existing "
                            "MatchScore rows (warmup performs the "
                            "INSERTs); includes Redis cache population "
                            "on the configured backend",
                        ),
                    )
                ).to_dict()
            )

            # Remove this size's jobs before building the next fixture so
            # eligible_jobs() sees exactly n active jobs per run.
            cleanup_fixture(fixture)
            fixtures.remove(fixture)
    finally:
        for fixture in fixtures:
            cleanup_fixture(fixture)

    return results
