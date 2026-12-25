"""Phase 4.2 tests: bounded batching, continuation, reconciliation."""

from unittest.mock import patch

from django.db.models import F
from django.test import TestCase, override_settings

from api import matching_work
from api.evidence import link_skill
from api.ingestion.persistence import bulk_upsert_jobs
from api.models import CandidateMatchWork, MatchCorpusState
from api.tests.test_phase42.helpers import (
    candidate_work,
    empty_stats,
    make_company,
    make_profile,
    make_record,
    make_skill,
    make_source,
)


class DrainTestBase(TestCase):
    def setUp(self):
        self._patcher = patch.object(matching_work, "_dispatch_drain")
        self.mock_dispatch = self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def _dirty_candidate(self, n: int) -> list[int]:
        ids = []
        for i in range(n):
            profile = make_profile()
            link_skill(profile, make_skill(f"Skill{i}"), source="manual", detail={})
            ids.append(profile.pk)
        return ids

    def _completed(self, profile_id):
        return {"status": "completed", "jobs_scored": 0}


class TestCandidateBatching(DrainTestBase):
    def test_batch_respects_configured_limit(self):
        self._dirty_candidate(5)
        stats = empty_stats()
        with override_settings(MATCH_DRAIN_CANDIDATE_BATCH_SIZE=2):
            self.assertTrue(matching_work._drain_candidate_batch(stats, set()))
        self.assertEqual(stats["candidate_rows_claimed"], 2)
        # Remaining rows still dirty -> next batch takes them.
        stats2 = empty_stats()
        with override_settings(MATCH_DRAIN_CANDIDATE_BATCH_SIZE=2):
            matching_work._drain_candidate_batch(stats2, set())
        self.assertEqual(stats2["candidate_rows_claimed"], 2)

    def test_drain_processes_all_over_multiple_batches(self):
        ids = self._dirty_candidate(5)
        with (
            override_settings(
                MATCH_DRAIN_CANDIDATE_BATCH_SIZE=2, MATCH_DRAIN_MAX_BATCHES=10
            ),
            patch(
                "api.matching_service.compute_and_persist_matches",
                side_effect=self._completed,
            ) as compute,
        ):
            stats = matching_work.drain_available_work()
        self.assertEqual(compute.call_count, 5)
        for pid in ids:
            work = candidate_work(pid)
            self.assertEqual(work.acked_generation, work.generation)
        self.assertFalse(stats["continued"])

    def test_continuation_dispatched_while_work_remains(self):
        self._dirty_candidate(3)
        with (
            override_settings(
                MATCH_DRAIN_CANDIDATE_BATCH_SIZE=1, MATCH_DRAIN_MAX_BATCHES=1
            ),
            patch(
                "api.matching_service.compute_and_persist_matches",
                side_effect=self._completed,
            ),
        ):
            stats = matching_work.drain_available_work()
        self.assertTrue(stats["continued"])
        self.mock_dispatch.assert_called()
        # Two of three rows are still dirty (claimable filter).
        self.assertEqual(
            CandidateMatchWork.objects.filter(
                generation__gt=F("acked_generation")
            ).count(),
            2,
        )

    def test_failed_work_remains_eligible(self):
        profile = self._dirty_candidate(1)[0]
        with patch(
            "api.matching_service.compute_and_persist_matches",
            side_effect=RuntimeError("boom"),
        ):
            matching_work.drain_available_work()
        work = candidate_work(profile)
        self.assertLess(work.acked_generation, work.generation)
        self.assertEqual(work.attempts, 1)


class TestCorpusBatching(DrainTestBase):
    def setUp(self):
        super().setUp()
        self.company = make_company()
        self.source = make_source(self.company)
        self.candidates = [make_profile() for _ in range(3)]

    def test_corpus_drains_over_multiple_batches(self):
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        with (
            override_settings(
                MATCH_DRAIN_CORPUS_BATCH_SIZE=1, MATCH_DRAIN_MAX_BATCHES=10
            ),
            patch(
                "api.matching_service.compute_and_persist_matches",
                side_effect=self._completed,
            ) as compute,
        ):
            stats = matching_work.drain_available_work()
        self.assertEqual(compute.call_count, 3)
        state = MatchCorpusState.objects.get(pk=1)
        self.assertEqual(state.drained_generation, state.generation)
        self.assertGreaterEqual(stats["corpus_batches"], 3)

    def test_reconciliation_is_idempotent(self):
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        with patch(
            "api.matching_service.compute_and_persist_matches",
            side_effect=self._completed,
        ) as compute:
            matching_work.drain_available_work()
            stats = matching_work.drain_available_work()
        self.assertEqual(compute.call_count, 3)
        self.assertEqual(stats["corpus_candidates_processed"], 0)
        self.assertFalse(stats["continued"])

    def test_sweep_finds_work_not_dispatched(self):
        """Marks made without any dispatch (e.g. broker was down) are
        still found by a later drain — the reconciliation guarantee."""
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        # No on_commit fired (TestCase); simulate by calling drain.
        with patch(
            "api.matching_service.compute_and_persist_matches",
            side_effect=self._completed,
        ) as compute:
            matching_work.drain_available_work()
        self.assertEqual(compute.call_count, 3)
        self.assertEqual(MatchCorpusState.objects.get(pk=1).drained_generation, 1)


class TestDrainTask(TestCase):
    def test_task_delegates_to_service(self):
        from api.tasks import drain_match_work

        with patch.object(
            matching_work, "drain_available_work", return_value={"ok": True}
        ) as drain:
            result = drain_match_work()
        drain.assert_called_once_with()
        self.assertEqual(result, {"ok": True})

    def test_task_retries_on_unexpected_error(self):
        # In eager/direct-call mode ``self.retry(exc=...)`` re-raises the
        # original exception; under a real worker it schedules a retry.
        from api.tasks import drain_match_work

        with patch.object(
            matching_work,
            "drain_available_work",
            side_effect=RuntimeError("db exploded"),
        ):
            with self.assertRaises(RuntimeError):
                drain_match_work()
