"""Phase 4.2 tests: durable work drives the real matching service."""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from api import matching_work
from api.evidence import link_skill
from api.ingestion.persistence import bulk_upsert_jobs
from api.models import CandidateMatchWork, Job, MatchCorpusState, MatchScore
from api.tests.test_phase42.helpers import (
    candidate_work,
    corpus_generation,
    make_company,
    make_profile,
    make_record,
    make_skill,
    make_source,
)


class TestRealMatchingIntegration(TestCase):
    """Drain runs the real ``compute_and_persist_matches`` (no mock):
    durable work must end in persisted MatchScore rows."""

    def setUp(self):
        self.company = make_company()
        self.source = make_source(self.company)
        self.profile = make_profile()
        link_skill(self.profile, make_skill("Python"), source="manual", detail={})

    def test_drain_persists_match_scores_for_active_jobs(self):
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        stats = matching_work.drain_available_work()

        job = Job.objects.get(external_id="j1")
        self.assertTrue(
            MatchScore.objects.filter(candidate=self.profile, job=job).exists()
        )
        # Both work channels acked.
        work = candidate_work(self.profile.pk)
        self.assertEqual(work.acked_generation, work.generation)
        self.assertEqual(
            MatchCorpusState.objects.get(pk=1).drained_generation,
            corpus_generation(),
        )
        self.assertGreater(stats["recomputed"], 0)

    def test_inactive_job_excluded_and_stale_row_removed(self):
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        matching_work.drain_available_work()
        job = Job.objects.get(external_id="j1")
        self.assertTrue(
            MatchScore.objects.filter(candidate=self.profile, job=job).exists()
        )

        # Deactivate via ORM (admin path marks dirty; emulate the mark
        # the admin save would produce) then drain again.
        Job.objects.filter(pk=job.pk).update(is_active=False)
        matching_work.mark_job_corpus_dirty()
        matching_work.drain_available_work()

        self.assertFalse(
            MatchScore.objects.filter(candidate=self.profile, job=job).exists()
        )

    def test_stale_outcome_keeps_work_pending_for_retry(self):
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        # Candidate row dirty; corpus pass also pending. First drain:
        # candidate compute reports "stale" -> not acked, retried later.
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "stale"},
        ):
            matching_work.drain_available_work()
        work = candidate_work(self.profile.pk)
        self.assertLess(work.acked_generation, work.generation)

        # Next drain with a healthy compute completes and acks. The
        # stale outcome set a retry-backoff claim expiry; simulate the
        # backoff elapsing.
        CandidateMatchWork.objects.update(
            claim_expires_at=timezone.now() - timedelta(seconds=1)
        )
        with patch(
            "api.matching_service.compute_and_persist_matches",
            return_value={"status": "completed"},
        ) as compute:
            matching_work.drain_available_work()
        self.assertGreaterEqual(compute.call_count, 1)
        work.refresh_from_db()
        self.assertEqual(work.acked_generation, work.generation)

    def test_repeated_drains_do_not_duplicate_scores(self):
        bulk_upsert_jobs([make_record(self.source, self.company, external_id="j1")])
        matching_work.drain_available_work()
        matching_work.drain_available_work()
        job = Job.objects.get(external_id="j1")
        # unique (candidate, job) — upsert path, still exactly one row.
        self.assertEqual(
            MatchScore.objects.filter(candidate=self.profile, job=job).count(),
            1,
        )
