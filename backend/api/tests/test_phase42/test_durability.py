"""Phase 4.2 tests: durability of matching work across failures."""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase

from api import matching_work
from api.evidence import link_skill
from api.models import CandidateMatchWork, MatchCorpusState
from api.tests.test_phase42.helpers import (
    candidate_work,
    corpus_generation,
    make_profile,
    make_skill,
)


class TestDispatchFailureDurability(TestCase):
    """A committed mark must survive broker/dispatch failure."""

    def test_dispatch_failure_leaves_work_recoverable(self):
        profile = make_profile()
        # Simulate broker-down at on_commit time: the dispatch raises,
        # _dispatch_drain swallows it, and the durable row remains.
        with patch("api.tasks.drain_match_work") as mock_task:
            mock_task.apply_async.side_effect = ConnectionError("broker down")
            with self.captureOnCommitCallbacks(execute=True):
                link_skill(profile, make_skill("Python"), source="manual", detail={})
        work = candidate_work(profile.pk)
        self.assertIsNotNone(work)
        self.assertEqual(work.generation, 1)

    def test_rollback_discards_mark(self):
        from django.db import transaction

        profile = make_profile()
        try:
            with transaction.atomic():
                link_skill(profile, make_skill("Go"), source="manual", detail={})
                raise RuntimeError("rollback")
        except RuntimeError:
            pass
        self.assertFalse(CandidateMatchWork.objects.exists())

    def test_corpus_mark_dispatch_failure_still_durable(self):
        with patch("api.tasks.drain_match_work") as mock_task:
            mock_task.apply_async.side_effect = OSError("redis down")
            with self.captureOnCommitCallbacks(execute=True):
                matching_work.mark_job_corpus_dirty()
        self.assertEqual(corpus_generation(), 1)


class TestDrainRecovery(TestCase):
    """The drain itself is the reconciliation path for missed dispatches."""

    def setUp(self):
        # Prevent continuation self-dispatch during direct drain calls.
        self._patcher = patch.object(matching_work, "_dispatch_drain")
        self.mock_dispatch = self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_missed_dispatch_recovered_by_drain(self):
        """No on_commit dispatch ever ran (TestCase never commits);
        the durable row alone is enough for the sweep/drain to find."""
        profile = make_profile()
        link_skill(profile, make_skill("Python"), source="manual", detail={})
        self.assertIsNotNone(candidate_work(profile.pk))

        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed", "jobs_scored": 0},
        ) as compute:
            stats = matching_work.drain_available_work()

        compute.assert_called_once_with(profile.pk)
        work = candidate_work(profile.pk)
        self.assertEqual(work.acked_generation, work.generation)
        self.assertEqual(stats["recomputed"], 1)
        self.assertFalse(stats["continued"])

    def test_worker_failure_does_not_ack(self):
        profile = make_profile()
        link_skill(profile, make_skill("Python"), source="manual", detail={})

        with patch(
            "api.matching_service.compute_and_persist_matches",
            side_effect=RuntimeError("worker exploded"),
        ):
            matching_work.drain_available_work()

        work = candidate_work(profile.pk)
        self.assertLess(work.acked_generation, work.generation)  # still dirty
        self.assertEqual(work.attempts, 1)
        self.assertIn("worker exploded", work.last_error)
        # Claim released with a retry backoff (not an ack).
        self.assertIsNotNone(work.claim_expires_at)
        self.assertGreater(work.claim_expires_at, work.updated_at)

    def test_retry_after_backoff_succeeds(self):
        from django.utils import timezone

        profile = make_profile()
        link_skill(profile, make_skill("Python"), source="manual", detail={})

        with patch(
            "api.matching_service.compute_and_persist_matches",
            side_effect=RuntimeError("transient"),
        ):
            matching_work.drain_available_work()

        # Simulate backoff expiry (worker restart / later sweep).
        CandidateMatchWork.objects.update(
            claim_expires_at=timezone.now() - timedelta(seconds=1)
        )

        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ):
            matching_work.drain_available_work()

        work = candidate_work(profile.pk)
        self.assertEqual(work.acked_generation, work.generation)
        self.assertEqual(work.attempts, 1)  # preserved for observability

    def test_expired_claim_is_recoverable(self):
        from django.utils import timezone

        profile = make_profile()
        link_skill(profile, make_skill("Python"), source="manual", detail={})
        # Simulate a crashed worker: claim held but expired.
        CandidateMatchWork.objects.update(
            claim_token="dead-worker",
            claimed_generation=1,
            claim_expires_at=timezone.now() - timedelta(seconds=1),
        )
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ):
            stats = matching_work.drain_available_work()
        self.assertEqual(stats["recomputed"], 1)
        self.assertEqual(
            candidate_work(profile.pk).acked_generation,
            candidate_work(profile.pk).generation,
        )

    def test_repeated_drain_is_idempotent(self):
        profile = make_profile()
        link_skill(profile, make_skill("Python"), source="manual", detail={})
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ) as compute:
            matching_work.drain_available_work()
            stats = matching_work.drain_available_work()
        self.assertEqual(compute.call_count, 1)
        self.assertEqual(stats["recomputed"], 0)
        self.assertFalse(stats["continued"])

    def test_rollback_of_corpus_mark_leaves_no_state(self):
        from django.db import transaction

        try:
            with transaction.atomic():
                matching_work.mark_job_corpus_dirty()
                raise RuntimeError("rollback")
        except RuntimeError:
            pass
        self.assertFalse(MatchCorpusState.objects.exists())
