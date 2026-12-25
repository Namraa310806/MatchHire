"""Phase 4.2 tests: claim/ack concurrency correctness."""

from unittest.mock import patch

from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from api import matching_work
from api.evidence import link_skill
from api.ingestion.persistence import bulk_upsert_jobs
from api.models import MatchCorpusState
from api.tests.test_phase42.helpers import (
    candidate_work,
    corpus_generation,
    empty_stats,
    make_company,
    make_profile,
    make_record,
    make_skill,
    make_source,
)


class TestCandidateClaimAck(TestCase):
    def setUp(self):
        self._patcher = patch.object(matching_work, "_dispatch_drain")
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        self.profile = make_profile()
        link_skill(self.profile, make_skill("Python"), source="manual", detail={})

    def _claim(self, token="tok-a"):
        """Simulate a worker claiming the row mid-flight."""
        with transaction.atomic():
            return matching_work._try_claim_candidate_row(
                self.profile.pk, timezone.now(), token
            )

    def test_live_claim_blocks_second_claim(self):
        claimed = self._claim()
        self.assertIsNotNone(claimed)
        # A second worker cannot claim while the claim is unexpired.
        self.assertIsNone(self._claim("tok-b"))
        # And the batch drain skips it too.
        stats = empty_stats()
        self.assertFalse(matching_work._drain_candidate_batch(stats, set()))
        self.assertEqual(stats["candidate_rows_claimed"], 0)

    def test_newer_generation_not_acked_by_older_worker(self):
        claimed = self._claim("tok-a")
        assert claimed is not None
        # A new mark lands while the worker is mid-compute.
        matching_work.mark_candidate_dirty(self.profile.pk)
        work = candidate_work(self.profile.pk)
        self.assertEqual(work.generation, 2)

        # Older worker finishes: acks only the generation it claimed.
        matching_work._finish_candidate_work(claimed.pk, "tok-a", "completed", None)
        work.refresh_from_db()
        self.assertEqual(work.acked_generation, 1)
        self.assertGreater(work.generation, work.acked_generation)  # still dirty

    def test_ack_clears_when_no_newer_mark(self):
        claimed = self._claim("tok-a")
        assert claimed is not None
        matching_work._finish_candidate_work(claimed.pk, "tok-a", "completed", None)
        work = candidate_work(self.profile.pk)
        self.assertEqual(work.acked_generation, work.generation)
        self.assertEqual(work.claim_token, "")

    def test_stale_outcome_releases_without_ack(self):
        claimed = self._claim("tok-a")
        assert claimed is not None
        matching_work._finish_candidate_work(claimed.pk, "tok-a", "stale", None)
        work = candidate_work(self.profile.pk)
        self.assertLess(work.acked_generation, work.generation)
        self.assertEqual(work.attempts, 0)  # stale is not a failure
        # Claim released but with retry backoff -> not immediately dirty-claimable
        self.assertIsNotNone(work.claim_expires_at)

    def test_finish_with_wrong_token_is_noop(self):
        claimed = self._claim("tok-a")
        assert claimed is not None
        matching_work._finish_candidate_work(claimed.pk, "tok-wrong", "completed", None)
        work = candidate_work(self.profile.pk)
        # Claim still held by tok-a; nothing acked.
        self.assertEqual(work.claim_token, "tok-a")
        self.assertLess(work.acked_generation, work.generation)

    def test_duplicate_delivery_is_idempotent(self):
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ) as compute:
            matching_work.drain_available_work()
            matching_work.drain_available_work()
        self.assertEqual(compute.call_count, 1)


class TestCorpusClaimAck(TestCase):
    def setUp(self):
        self._patcher = patch.object(matching_work, "_dispatch_drain")
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        company = make_company()
        self.source = make_source(company)
        bulk_upsert_jobs([make_record(self.source, company, external_id="j1")])
        self.profile = make_profile()

    def _state(self):
        return MatchCorpusState.objects.get(pk=1)

    def test_corpus_pass_acks_after_full_drain(self):
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ):
            matching_work.drain_available_work()
        state = self._state()
        self.assertEqual(state.drained_generation, state.generation)
        self.assertIsNone(state.pass_generation)
        self.assertEqual(state.cursor, 0)
        self.assertEqual(state.claim_token, "")

    def test_mark_during_pass_starts_new_pass_not_ack(self):
        with override_settings(MATCH_DRAIN_MAX_BATCHES=1):
            # First drain: pass for gen=1 completes the batch but a new
            # mark lands during compute -> pass must NOT be acked.
            def compute_then_mark(profile_id):
                matching_work.mark_job_corpus_dirty()
                return {"status": "completed"}

            with patch(
                "api.matching_service.compute_and_persist_matches",
                side_effect=compute_then_mark,
            ):
                matching_work.drain_available_work()
            state = self._state()
            # generation bumped to 2 mid-pass; drained stays 0.
            self.assertEqual(state.generation, 2)
            self.assertEqual(state.drained_generation, 0)
            self.assertEqual(state.pass_generation, 2)
            self.assertEqual(state.cursor, 0)

            # Second drain completes pass for gen=2.
            with patch(
                "api.matching_service.compute_and_persist_matches",
                return_value={"status": "completed"},
            ):
                matching_work.drain_available_work()
            state = self._state()
            self.assertEqual(state.drained_generation, 2)

    def test_live_corpus_claim_blocks_concurrent_batch(self):
        state = self._state()
        state.claim_token = "other-worker"
        state.claim_expires_at = timezone.now() + timezone.timedelta(seconds=600)
        state.save()
        stats = empty_stats()
        self.assertFalse(matching_work._drain_corpus_batch(stats, set()))
        self.assertEqual(stats["corpus_batches"], 0)

    def test_expired_corpus_claim_is_recoverable(self):
        state = self._state()
        state.claim_token = "dead-worker"
        state.claim_expires_at = timezone.now() - timezone.timedelta(seconds=1)
        state.save()
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ):
            stats = matching_work.drain_available_work()
        self.assertGreater(stats["corpus_candidates_processed"], 0)
        self.assertEqual(self._state().drained_generation, 1)

    def test_corpus_and_candidate_work_do_not_erase_each_other(self):
        # Candidate-specific dirty row AND corpus dirty at once.
        link_skill(self.profile, make_skill("Go"), source="manual", detail={})
        bulk_upsert_jobs(
            [make_record(self.source, self.source.company, external_id="j2")]
        )
        self.assertEqual(corpus_generation(), 2)
        self.assertEqual(candidate_work(self.profile.pk).generation, 1)

        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ) as compute:
            matching_work.drain_available_work()

        # Candidate processed once (candidate batch claims row; corpus
        # pass skips already-processed ids), both states acked.
        compute.assert_called_once_with(self.profile.pk)
        work = candidate_work(self.profile.pk)
        self.assertEqual(work.acked_generation, work.generation)
        state = self._state()
        self.assertEqual(state.drained_generation, state.generation)
