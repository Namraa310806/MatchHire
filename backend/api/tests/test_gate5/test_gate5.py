"""Gate 5 tests: Redis caching, generations, invalidation, failure modes."""

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from django.test import SimpleTestCase
from redis.exceptions import RedisError

from api import cache_service
from api.matching_service import (
    compute_and_persist_matches,
    match_score_for,
    top_match_scores,
)
from api.models import Job, MatchScore
from api.resume.services import invalidate_matching_caches
from api.tests.test_gate4.test_gate4 import Gate4Base, make_record


def _fake_score(candidate_id: int, job_id: int, final: str = "0.5000") -> MatchScore:
    """Unsaved MatchScore instance — cache payloads never hit the DB."""
    return MatchScore(
        candidate_id=candidate_id,
        job_id=job_id,
        base_score=Decimal(final),
        final_score=Decimal(final),
        skill_similarity=Decimal("0.5"),
        experience_match=Decimal("0.5"),
        keyword_overlap=Decimal("0.5"),
    )


class CacheServiceKeyTests(SimpleTestCase):
    """Exact key construction, TTLs, and canonical filter hashing."""

    def setUp(self):
        cache.clear()

    def test_match_key_formats(self):
        self.assertEqual(cache_service._match_score_key(7, 42), "match:7:42")
        self.assertEqual(cache_service._top50_key(7), "match:7:top50")
        self.assertTrue(
            cache_service._jobs_list_key("ab" * 32).startswith("jobs:list:")
        )

    def test_different_users_produce_different_keys(self):
        cache_service.store_match_results(1, cache_service.MatchGenerations(0, 0), [
            _fake_score(1, 5)
        ], score_epoch=0, sponsored_job_ids=set())
        cache_service.store_match_results(2, cache_service.MatchGenerations(0, 0), [
            _fake_score(2, 5)
        ], score_epoch=0, sponsored_job_ids=set())
        self.assertEqual(cache_service.get_match_score(1, 5)["job_id"], 5)
        self.assertEqual(cache_service.get_match_score(2, 5)["job_id"], 5)
        # Distinct namespaces: deleting one user's view cannot leak.
        self.assertNotEqual(
            cache_service._match_score_key(1, 5),
            cache_service._match_score_key(2, 5),
        )

    def test_filter_hash_canonical_ordering(self):
        f1 = {"role_type": "internship", "company": [3, 1, 2], "q": "python"}
        f2 = {"q": "python", "company": [2, 3, 1], "role_type": "internship"}
        h1 = cache_service.jobs_list_filter_hash(
            page=1, page_size=20, ordering="-posted_date", filters=f1
        )
        h2 = cache_service.jobs_list_filter_hash(
            page=1, page_size=20, ordering="-posted_date", filters=f2
        )
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 64)

    def test_filter_hash_distinguishes_every_dimension(self):
        base = {"page": 1, "page_size": 20, "ordering": "-posted_date",
                "filters": {"role_type": "internship"}}
        variants = [
            dict(base, page=2),
            dict(base, page_size=10),
            dict(base, ordering="posted_date"),
            dict(base, filters={"role_type": "full-time"}),
            dict(base, filters={"role_type": "internship", "location": "Pune"}),
        ]
        hashes = {
            cache_service.jobs_list_filter_hash(**base),
            *(
                cache_service.jobs_list_filter_hash(**v)
                for v in variants
            ),
        }
        self.assertEqual(len(hashes), 1 + len(variants))

    def test_ttls_centralized(self):
        self.assertEqual(cache_service.MATCH_ENTRY_TTL, 24 * 60 * 60)
        self.assertEqual(cache_service.TOP50_TTL, 24 * 60 * 60)
        self.assertEqual(cache_service.JOBS_LIST_TTL, 60 * 60)
        # Payloads actually carry those TTLs.
        with patch("api.cache_service.cache") as mock_cache:
            mock_cache.get.return_value = None
            cache_service.store_match_results(
                1, cache_service.MatchGenerations(0, 0), [_fake_score(1, 5)],
                score_epoch=0, sponsored_job_ids=set(),
            )
            ttls = {call.kwargs.get("timeout") for call in mock_cache.set.call_args_list}
            self.assertEqual(ttls, {cache_service.MATCH_ENTRY_TTL, cache_service.TOP50_TTL})


class MatchCacheRoundTripTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_score_roundtrip_matches_persisted_values(self):
        score = _fake_score(3, 9, "0.8234")
        cache_service.store_match_results(
            3, cache_service.MatchGenerations(0, 0), [score], score_epoch=0,
            sponsored_job_ids=set(),
        )
        data = cache_service.get_match_score(3, 9)
        self.assertIsNotNone(data)
        assert data is not None
        self.assertEqual(data["job_id"], 9)
        self.assertEqual(data["final_score"], "0.8234")
        self.assertEqual(data["skill_similarity"], "0.5")

    def test_top50_roundtrip_and_deterministic_order(self):
        scores = [
            _fake_score(1, 1, "0.3000"),
            _fake_score(1, 2, "0.9000"),
            _fake_score(1, 3, "0.9000"),  # tie -> job_id asc
        ]
        cache_service.store_match_results(
            1, cache_service.MatchGenerations(0, 0), scores, score_epoch=0,
            sponsored_job_ids=set(),
        )
        items = cache_service.get_top50_matches(1)
        assert items is not None
        self.assertEqual([i["job_id"] for i in items], [2, 3, 1])

    def test_missing_keys_are_misses(self):
        self.assertIsNone(cache_service.get_match_score(1, 1))
        self.assertIsNone(cache_service.get_top50_matches(1))

    def test_malformed_payload_is_miss(self):
        key = cache_service._match_score_key(1, 5)
        cache.set(key, "not-json{{{")
        self.assertIsNone(cache_service.get_match_score(1, 5))
        cache.set(key, json.dumps({"v": 99, "gen": {}, "data": {}}))
        self.assertIsNone(cache_service.get_match_score(1, 5))
        cache.set(key, json.dumps({"v": 1, "gen": {}, "data": "scalar"}))
        self.assertIsNone(cache_service.get_match_score(1, 5))

    def test_generation_invalidation_makes_payload_miss(self):
        cache_service.store_match_results(
            1, cache_service.MatchGenerations(0, 0), [_fake_score(1, 5)],
            score_epoch=0, sponsored_job_ids=set(),
        )
        self.assertIsNotNone(cache_service.get_match_score(1, 5))
        cache_service.invalidate_candidate_matches(1)
        self.assertIsNone(cache_service.get_match_score(1, 5))
        self.assertIsNone(cache_service.get_top50_matches(1))
        # Other candidates unaffected.
        cache_service.store_match_results(
            2, cache_service.MatchGenerations(0, 0), [_fake_score(2, 5)],
            score_epoch=0, sponsored_job_ids=set(),
        )
        self.assertIsNotNone(cache_service.get_match_score(2, 5))

    def test_job_generation_invalidation_makes_all_match_payloads_miss(self):
        cache_service.store_match_results(
            1, cache_service.MatchGenerations(0, 0), [_fake_score(1, 5)],
            score_epoch=0, sponsored_job_ids=set(),
        )
        cache_service.store_match_results(
            2, cache_service.MatchGenerations(0, 0), [_fake_score(2, 5)],
            score_epoch=0, sponsored_job_ids=set(),
        )
        cache_service.invalidate_job_caches()
        self.assertIsNone(cache_service.get_match_score(1, 5))
        self.assertIsNone(cache_service.get_match_score(2, 5))
        self.assertIsNone(cache_service.get_top50_matches(1))

    def test_stale_inflight_fill_cannot_overwrite_newer_invalidation(self):
        """Write stamped with pre-invalidation generations is rejected."""
        old = cache_service.capture_match_generations(1)
        cache_service.invalidate_candidate_matches(1)  # mutation commits
        cache_service.store_match_results(
            1, old, [_fake_score(1, 5)], score_epoch=0,
            sponsored_job_ids=set(),
        )
        self.assertIsNone(cache_service.get_match_score(1, 5))
        # A fill that captured AFTER invalidation serves normally.
        new = cache_service.capture_match_generations(1)
        cache_service.store_match_results(
            1, new, [_fake_score(1, 5)], score_epoch=0,
            sponsored_job_ids=set(),
        )
        self.assertIsNotNone(cache_service.get_match_score(1, 5))

    def test_older_scoring_run_cannot_overwrite_newer_epoch(self):
        """Fencing: delayed write from an older run is always a miss.

        Simulates two overlapping scoring runs for one candidate. Both
        captured the same generations; run A committed first (epoch 1),
        run B second (epoch 2). Whatever order the post-commit cache
        writes land in, only epoch-2 payloads are served.
        """
        gens = cache_service.capture_match_generations(1)
        epoch_a = cache_service.advance_score_epoch(1)  # run A commits
        epoch_b = cache_service.advance_score_epoch(1)  # run B commits
        self.assertEqual((epoch_a, epoch_b), (1, 2))

        # Newer run populates first, then the older run's delayed write.
        cache_service.store_match_results(
            1, gens, [_fake_score(1, 5, "0.9000")], score_epoch=epoch_b,
            sponsored_job_ids=set(),
        )
        cache_service.store_match_results(
            1, gens, [_fake_score(1, 5, "0.1000")], score_epoch=epoch_a,
            sponsored_job_ids=set(),
        )
        data = cache_service.get_match_score(1, 5)
        assert data is not None
        self.assertEqual(data["final_score"], "0.9000")

        # Reverse write order: old write lands first, still fenced.
        cache_service.store_match_results(
            1, gens, [_fake_score(1, 5, "0.1000")], score_epoch=epoch_a,
            sponsored_job_ids=set(),
        )
        cache_service.store_match_results(
            1, gens, [_fake_score(1, 5, "0.9000")], score_epoch=epoch_b,
            sponsored_job_ids=set(),
        )
        data = cache_service.get_match_score(1, 5)
        assert data is not None
        self.assertEqual(data["final_score"], "0.9000")


class CacheFailureTests(SimpleTestCase):
    """Redis outage behavior: misses/no-ops, never exceptions."""

    def setUp(self):
        cache.clear()

    def _redis_down(self, mock_cache: MagicMock) -> None:
        mock_cache.get.side_effect = RedisError("down")
        mock_cache.set.side_effect = RedisError("down")
        mock_cache.add.side_effect = RedisError("down")
        mock_cache.incr.side_effect = RedisError("down")

    def test_read_failure_is_miss(self):
        with patch("api.cache_service.cache") as m:
            self._redis_down(m)
            self.assertIsNone(cache_service.get_match_score(1, 5))
            self.assertIsNone(cache_service.get_top50_matches(1))
            self.assertIsNone(
                cache_service.get_jobs_list(
                    page=1, page_size=20, ordering="", filters={}
                )
            )

    def test_write_failure_does_not_raise(self):
        with patch("api.cache_service.cache") as m:
            self._redis_down(m)
            # store_match_results swallows per-key write failures
            cache_service.store_match_results(
                1, cache_service.MatchGenerations(0, 0), [_fake_score(1, 5)],
                score_epoch=0, sponsored_job_ids=set(),
            )
            self.assertFalse(
                cache_service.set_jobs_list(
                    page=1, page_size=20, ordering="", filters={}, data={"x": 1}
                )
            )

    def test_invalidation_failure_does_not_raise(self):
        with patch("api.cache_service.cache") as m:
            self._redis_down(m)
            cache_service.invalidate_candidate_matches(1)
            cache_service.invalidate_job_caches()

    def test_non_serializable_jobs_payload_rejected(self):
        self.assertFalse(
            cache_service.set_jobs_list(
                page=1,
                page_size=20,
                ordering="",
                filters={},
                data={"bad": object()},
            )
        )


class JobListCacheTests(SimpleTestCase):
    FILTERS = {"role_type": "internship", "location": "Pune"}

    def setUp(self):
        cache.clear()

    def _set(self, data=None, **over):
        kwargs = {
            "page": 1, "page_size": 20, "ordering": "-posted_date",
            "filters": self.FILTERS,
            "data": data if data is not None else {"jobs": [1, 2]},
        }
        kwargs.update(over)
        return cache_service.set_jobs_list(**kwargs)

    def test_roundtrip_same_logical_response(self):
        self.assertTrue(self._set())
        got = cache_service.get_jobs_list(
            page=1, page_size=20, ordering="-posted_date", filters=self.FILTERS
        )
        self.assertEqual(got, {"jobs": [1, 2]})

    def test_equivalent_filter_order_is_hit(self):
        self._set()
        got = cache_service.get_jobs_list(
            page=1,
            page_size=20,
            ordering="-posted_date",
            filters={"location": "Pune", "role_type": "internship"},
        )
        self.assertEqual(got, {"jobs": [1, 2]})

    def test_distinct_dimensions_do_not_collide(self):
        self._set()
        for over in (
            {"page": 2},
            {"page_size": 10},
            {"ordering": "posted_date"},
            {"filters": {"role_type": "full-time"}},
        ):
            self.assertIsNone(
                cache_service.get_jobs_list(
                    page=over.get("page", 1),
                    page_size=over.get("page_size", 20),
                    ordering=over.get("ordering", "-posted_date"),
                    filters=over.get("filters", self.FILTERS),
                )
            )

    def test_job_invalidation_stale_fills_inflight(self):
        gen = cache_service.jobs_list_generation_snapshot()
        # Mutation commits and invalidates while the request is mid-read.
        cache_service.invalidate_job_caches()
        cache_service.set_jobs_list_with_generation(
            page=1, page_size=20, ordering="-posted_date",
            filters=self.FILTERS, data={"jobs": ["stale"]}, generation=gen,
        )
        self.assertIsNone(
            cache_service.get_jobs_list(
                page=1, page_size=20, ordering="-posted_date",
                filters=self.FILTERS,
            )
        )
        # Fill captured after invalidation is served.
        cache_service.set_jobs_list_with_generation(
            page=1, page_size=20, ordering="-posted_date",
            filters=self.FILTERS, data={"jobs": ["fresh"]},
            generation=cache_service.jobs_list_generation_snapshot(),
        )
        self.assertEqual(
            cache_service.get_jobs_list(
                page=1, page_size=20, ordering="-posted_date",
                filters=self.FILTERS,
            ),
            {"jobs": ["fresh"]},
        )


class MatchCacheIntegrationTests(Gate4Base):
    """Gate 4 pipeline -> Gate 5 cache population and invalidation."""

    def setUp(self):
        super().setUp()
        cache.clear()

    def _setup_scored_job(self):
        self.ingest(make_record(self.source, self.company, external_id="a"))
        job = Job.objects.get()
        self.add_candidate_skill("Python")
        return job

    def test_completed_run_populates_match_caches(self):
        job = self._setup_scored_job()
        result = compute_and_persist_matches(self.profile.id)
        self.assertEqual(result["status"], "completed")

        row = MatchScore.objects.get(candidate=self.profile, job=job)
        data = cache_service.get_match_score(self.profile.id, job.id)
        self.assertIsNotNone(data)
        assert data is not None
        # Cached values correspond to the persisted MatchScore.
        self.assertEqual(data["final_score"], str(row.final_score))
        self.assertEqual(data["base_score"], str(row.base_score))
        self.assertEqual(data["skill_similarity"], str(row.skill_similarity))

        top = cache_service.get_top50_matches(self.profile.id)
        assert top is not None
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0]["job_id"], job.id)

    def test_cache_written_only_after_persist(self):
        self._setup_scored_job()
        seen = {}

        real_store = cache_service.store_match_results

        def spy(candidate_id, generations, scores, score_epoch, sponsored_job_ids):
            # At cache-write time the MatchScore rows must already exist.
            seen["rows_at_write"] = MatchScore.objects.filter(
                candidate_id=candidate_id
            ).count()
            seen["scores_arg"] = len(scores)
            seen["epoch"] = score_epoch
            return real_store(
                candidate_id, generations, scores, score_epoch, sponsored_job_ids
            )

        with patch("api.cache_service.store_match_results", side_effect=spy):
            compute_and_persist_matches(self.profile.id)
        self.assertGreater(seen["rows_at_write"], 0)
        self.assertEqual(seen["rows_at_write"], seen["scores_arg"])

    def test_failed_scoring_publishes_no_cache(self):
        self._setup_scored_job()
        with patch(
            "api.matching_service.score_candidate_for_jobs",
            side_effect=RuntimeError("boom"),
        ):
            with pytest.raises(RuntimeError):
                compute_and_persist_matches(self.profile.id)
        self.assertIsNone(cache_service.get_top50_matches(self.profile.id))
        for job in Job.objects.all():
            self.assertIsNone(
                cache_service.get_match_score(self.profile.id, job.id)
            )

    def test_stale_run_publishes_no_cache(self):
        self._setup_scored_job()
        real = __import__(
            "api.matching_service", fromlist=["_input_fingerprint"]
        )._input_fingerprint
        calls = {"n": 0}

        def flaky(profile, job_ids):
            calls["n"] += 1
            if calls["n"] == 2:
                return "different"
            return real(profile, job_ids)

        with patch("api.matching_service._input_fingerprint", side_effect=flaky):
            result = compute_and_persist_matches(self.profile.id)
        self.assertEqual(result["status"], "stale")
        self.assertIsNone(cache_service.get_top50_matches(self.profile.id))

    def test_profile_invalidation_clears_match_caches(self):
        job = self._setup_scored_job()
        compute_and_persist_matches(self.profile.id)
        self.assertIsNotNone(cache_service.get_match_score(self.profile.id, job.id))

        invalidate_matching_caches(self.profile.id)
        self.assertIsNone(cache_service.get_match_score(self.profile.id, job.id))
        self.assertIsNone(cache_service.get_top50_matches(self.profile.id))

        # Recompute repopulates from fresh persisted rows.
        compute_and_persist_matches(self.profile.id)
        self.assertIsNotNone(cache_service.get_match_score(self.profile.id, job.id))

    def test_older_task_cannot_repopulate_after_invalidation(self):
        job = self._setup_scored_job()
        compute_and_persist_matches(self.profile.id)
        row = MatchScore.objects.get(candidate=self.profile, job=job)

        # Simulate: task captured generations, then a profile mutation
        # invalidated caches, then the stale task finishes and writes.
        stale_gens = cache_service.MatchGenerations(candidate=0, jobs=0)
        invalidate_matching_caches(self.profile.id)
        cache_service.store_match_results(
            self.profile.id, stale_gens, [row], score_epoch=0,
            sponsored_job_ids=set(),
        )
        self.assertIsNone(cache_service.get_match_score(self.profile.id, job.id))

    def test_job_insert_invalidates_match_and_list_caches(self):
        job = self._setup_scored_job()
        compute_and_persist_matches(self.profile.id)
        self.assertIsNotNone(cache_service.get_match_score(self.profile.id, job.id))

        self.ingest(
            make_record(
                self.source,
                self.company,
                external_id="b",
                application_url="https://acme.com/jobs/b",
            )
        )
        # jgen bumped -> every candidate's match payload is a miss.
        self.assertIsNone(cache_service.get_match_score(self.profile.id, job.id))
        self.assertIsNone(cache_service.get_top50_matches(self.profile.id))

    def test_unchanged_reingest_does_not_invalidate(self):
        self._setup_scored_job()
        compute_and_persist_matches(self.profile.id)
        job = Job.objects.get()
        self.assertIsNotNone(cache_service.get_match_score(self.profile.id, job.id))

        # Same record again: last_seen_at touch only, no content change.
        self.ingest(make_record(self.source, self.company, external_id="a"))
        self.assertIsNotNone(cache_service.get_match_score(self.profile.id, job.id))

    def test_content_update_invalidates_match_caches(self):
        self._setup_scored_job()
        compute_and_persist_matches(self.profile.id)
        job = Job.objects.get()
        self.assertIsNotNone(cache_service.get_match_score(self.profile.id, job.id))

        self.ingest(
            make_record(
                self.source,
                self.company,
                external_id="a",
                description="Totally different role now.",
            )
        )
        self.assertIsNone(cache_service.get_match_score(self.profile.id, job.id))

    def test_cache_miss_falls_back_to_database(self):
        job = self._setup_scored_job()
        compute_and_persist_matches(self.profile.id)
        cache.clear()

        self.assertIsNone(cache_service.get_match_score(self.profile.id, job.id))
        row = match_score_for(self.profile.id, job.id)
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row.final_score, MatchScore.objects.get().final_score)

        top = top_match_scores(self.profile)
        self.assertEqual([s.job_id for s in top], [job.id])

    def test_epoch_increment_failure_publishes_no_cache(self):
        """Epoch advance fails -> DB scoring succeeds, cache stays empty.

        Simulates a Redis failure scoped to the epoch INCR only: every
        other cache operation still works. The run must complete and
        persist MatchScore rows, but store_match_results must refuse
        to publish because score_epoch == -1 can never match a real
        counter (always >= 0).
        """
        self._setup_scored_job()
        real_increment = cache_service._increment

        def flaky_increment(key):
            if key == cache_service._score_epoch_key(self.profile.id):
                return None
            return real_increment(key)

        with patch(
            "api.cache_service._increment", side_effect=flaky_increment
        ):
            result = compute_and_persist_matches(self.profile.id)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(MatchScore.objects.count(), 1)
        job = Job.objects.get()
        self.assertIsNone(
            cache_service.get_match_score(self.profile.id, job.id)
        )
        self.assertIsNone(cache_service.get_top50_matches(self.profile.id))

    def test_cache_write_failure_does_not_fail_scoring(self):
        self._setup_scored_job()
        with patch("api.cache_service.cache") as m:
            m.get.return_value = None
            m.set.side_effect = RedisError("down")
            m.add.return_value = True
            m.incr.return_value = 1
            result = compute_and_persist_matches(self.profile.id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(MatchScore.objects.count(), 1)
