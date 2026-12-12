"""Suite D — cache-layer benchmarks (Gate 5 ``cache_service``).

Requires a real Redis-backed Django cache. If the configured backend is
LocMemCache (e.g. test settings) the suite reports ``skipped`` records —
LocMem numbers are NEVER reported as Redis performance.

Ordering matters for correctness of the measurements: generation reads
are validated on every hit, so invalidation/epoch benchmarks run LAST.
Cache population is measured via the same three-call sequence
``compute_and_persist_matches`` performs post-commit.
"""

from django.conf import settings
from django.core.cache import cache

from api import cache_service
from api.matching_service import match_score_for, top_match_scores
from api.models import MatchScore
from bench.djfixtures import DbFixture, build_fixture, cleanup_fixture
from bench.runner import Benchmark, run_benchmark, skipped_result
from bench.workloads import BATCH_SIZE_PRESETS

CACHE_SPEC = BATCH_SIZE_PRESETS["large"]  # 1000 jobs -> realistic top50/store cost
CACHE_ITERATIONS = 200
STORE_ITERATIONS = 10


def _backend_name() -> str:
    return str(settings.CACHES["default"]["BACKEND"])


def _is_redis() -> bool:
    return "redis" in _backend_name().lower()


def _cache_location() -> str:
    return str(settings.CACHES["default"].get("LOCATION", ""))


def _redis_client():
    import redis

    return redis.Redis.from_url(_cache_location())


def _purge_candidate_keys(client, candidate_id: int) -> None:
    """Delete every cache key this benchmark could have created.

    Django's RedisCache stores keys with a ``:VERSION:`` prefix
    (e.g. ``:1:match:8:123``), so patterns must glob the full key.
    """
    patterns = [
        f"*:match:{candidate_id}:*",  # individual scores + top50
        f"*:match:cgen:{candidate_id}",
        f"*:match:epoch:{candidate_id}",
    ]
    for pattern in patterns:
        for key in client.scan_iter(match=pattern):
            client.delete(key)


def _cache_info() -> dict:
    info: dict = {"backend": _backend_name(), "location": _cache_location()}
    try:
        client = _redis_client()
        server = client.info("server")
        info["redis_version"] = server.get("redis_version")
        info["redis_mode"] = server.get("redis_mode")
    except Exception as exc:  # noqa: BLE001 - reported, not fatal
        info["redis_version"] = None
        info["redis_error"] = str(exc)
    return info


def cache_benchmarks() -> list[dict]:
    """Run cache benchmarks, returning result dicts (or skipped records)."""
    if not _is_redis():
        reason = (
            f"cache backend is {_backend_name()!r}, not Redis; LocMemCache "
            "measurements are not equivalent and are not reported as "
            "Redis performance"
        )
        names = [
            "match_score_hit",
            "top50_hit",
            "match_score_miss",
            "top50_cold_miss",
            "db_fallback_single",
            "db_fallback_top50",
            "store_match_results",
            "invalidate_candidate",
            "invalidate_jobs",
            "advance_epoch",
        ]
        return [skipped_result(f"cache.{n}", "cache", reason) for n in names]

    # Connectivity check — a configured-but-dead Redis must skip, not crash.
    try:
        cache.set("bench:ping", "1", timeout=30)
        cache.delete("bench:ping")
    except Exception as exc:  # noqa: BLE001
        reason = f"Redis cache unreachable at {_cache_location()}: {exc}"
        return [
            skipped_result(f"cache.{n}", "cache", reason)
            for n in (
                "match_score_hit",
                "top50_hit",
                "match_score_miss",
                "top50_cold_miss",
                "db_fallback_single",
                "db_fallback_top50",
                "store_match_results",
                "invalidate_candidate",
                "invalidate_jobs",
                "advance_epoch",
            )
        ]

    fixture: DbFixture | None = None
    benches: list[Benchmark] = []
    try:
        fixture = build_fixture(CACHE_SPEC)
        pid = fixture.profile.id
        job_id = fixture.jobs[0].id

        # Untimed setup run: persists MatchScore rows AND populates the
        # match caches through the real post-commit path.
        from api.matching_service import compute_and_persist_matches

        outcome = compute_and_persist_matches(pid)
        if outcome.get("status") != "completed":
            raise RuntimeError(f"fixture scoring failed: {outcome}")

        rows = list(MatchScore.objects.filter(candidate_id=pid).order_by("job_id"))
        profile = fixture.profile
        info = _cache_info()
        base_config = {
            "n_jobs": len(fixture.jobs),
            "n_scores": len(rows),
            **info,
        }

        def hit_single() -> object:
            return cache_service.get_match_score(pid, job_id)

        def hit_top50() -> object:
            return cache_service.get_top50_matches(pid)

        def miss_absent() -> object:
            # job_id far outside the fixture's id range -> payload absent
            return cache_service.get_match_score(pid, 2**40)

        benches.extend(
            [
                Benchmark(
                    name="cache.match_score_hit",
                    suite="cache",
                    description=(
                        "get_match_score: payload GET + generation/epoch "
                        "validation reads on a populated entry"
                    ),
                    fn=hit_single,
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="reads",
                    config=base_config,
                ),
                Benchmark(
                    name="cache.top50_hit",
                    suite="cache",
                    description=(
                        "get_top50_matches: top-50 payload GET + "
                        "generation/epoch validation"
                    ),
                    fn=hit_top50,
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="reads",
                    config=base_config,
                ),
                Benchmark(
                    name="cache.match_score_miss_absent",
                    suite="cache",
                    description=(
                        "get_match_score for a job_id with no payload: "
                        "miss path (payload GET + generation reads)"
                    ),
                    fn=miss_absent,
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="reads",
                    config=base_config,
                ),
            ]
        )

        # Cold top50: delete the key once (untimed), then every read is a
        # genuine miss until something rewrites it.
        try:
            cache.delete(cache_service._top50_key(pid))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass

        benches.append(
            Benchmark(
                name="cache.top50_cold_miss",
                suite="cache",
                description=(
                    "get_top50_matches after the payload key was deleted: "
                    "cold-miss path, no DB fallback inside cache_service"
                ),
                fn=hit_top50,
                warmup=10,
                iterations=CACHE_ITERATIONS,
                work_per_iteration=1,
                work_unit="reads",
                config=base_config,
                notes=(
                    "cache_service returns None on miss; DB fallback "
                    "cost is measured separately below",
                ),
            )
        )

        # Authoritative DB fallbacks (what a future read endpoint pays
        # on a cache miss).
        benches.extend(
            [
                Benchmark(
                    name="cache.db_fallback_single",
                    suite="cache",
                    description=(
                        "match_score_for: single-row MatchScore lookup "
                        "— the DB fallback for one match score"
                    ),
                    fn=lambda: match_score_for(pid, job_id),
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="queries",
                    config=base_config,
                ),
                Benchmark(
                    name="cache.db_fallback_top50",
                    suite="cache",
                    description=(
                        "top_match_scores(limit=50): ranked MatchScore "
                        "query — the DB fallback for the top-50 list"
                    ),
                    fn=lambda: top_match_scores(profile),
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="queries",
                    config=base_config,
                ),
            ]
        )

        # Cache population: the exact post-commit sequence.
        def populate() -> None:
            gens = cache_service.capture_match_generations(pid)
            epoch = cache_service.advance_score_epoch(pid)
            cache_service.store_match_results(
                pid,
                gens,
                rows,
                epoch,
                sponsored_job_ids={j.id for j in fixture.jobs if j.is_sponsored},
            )

        benches.append(
            Benchmark(
                name="cache.store_match_results",
                suite="cache",
                description=(
                    "Post-commit population: capture generations + "
                    "advance epoch + write N individual payloads + "
                    "top-50 payload (same calls compute_and_persist_matches "
                    "makes after commit)"
                ),
                fn=populate,
                warmup=1,
                iterations=STORE_ITERATIONS,
                work_per_iteration=len(rows) + 1,
                work_unit="payload_writes",
                config=base_config,
            )
        )

        # Invalidation costs — run last; they intentionally stale the
        # payloads measured above.
        benches.extend(
            [
                Benchmark(
                    name="cache.invalidate_candidate_matches",
                    suite="cache",
                    description=(
                        "invalidate_candidate_matches: candidate "
                        "generation INCR (all match:{uid}:* become misses)"
                    ),
                    fn=lambda: cache_service.invalidate_candidate_matches(pid),
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="invalidations",
                    config=base_config,
                ),
                Benchmark(
                    name="cache.invalidate_job_caches",
                    suite="cache",
                    description=(
                        "invalidate_job_caches: job-match + job-list "
                        "generation INCRs (conservatively misses ALL "
                        "candidates' match caches)"
                    ),
                    fn=cache_service.invalidate_job_caches,
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="invalidations",
                    config=base_config,
                ),
                Benchmark(
                    name="cache.advance_score_epoch",
                    suite="cache",
                    description=(
                        "advance_score_epoch: per-candidate epoch INCR "
                        "(fencing token, called inside scoring txn)"
                    ),
                    fn=lambda: cache_service.advance_score_epoch(pid),
                    warmup=10,
                    iterations=CACHE_ITERATIONS,
                    work_per_iteration=1,
                    work_unit="increments",
                    config=base_config,
                ),
            ]
        )

        # Execute while the fixture (and its persisted MatchScore rows)
        # is still alive; cleanup in `finally` runs after this.
        results = [run_benchmark(b).to_dict() for b in benches]
    finally:
        if fixture is not None:
            pid = fixture.profile.id
            try:
                client = _redis_client()
                _purge_candidate_keys(client, pid)
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
            cleanup_fixture(fixture)

    return results
