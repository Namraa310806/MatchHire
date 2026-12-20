"""Phase 4.1 tests: inactive jobs excluded from MatchScore DB fallbacks."""

from decimal import Decimal

from django.test import TestCase

from api.matching_service import match_score_for, top_match_scores
from api.models import (
    CandidateProfile,
    Company,
    IngestionSource,
    Job,
    MatchScore,
    User,
)

D = Decimal


def _score(candidate, job, final):
    return MatchScore.objects.create(
        candidate=candidate,
        job=job,
        base_score=D("0.5000"),
        final_score=D(final),
        skill_similarity=D("0.5000"),
        experience_match=D("0.5000"),
        keyword_overlap=D("0.5000"),
    )


class TestInactiveJobFallbacks(TestCase):
    """The DB fallback paths (used on cache miss/unavailable) must never
    return MatchScore rows for inactive jobs, even though the rows
    themselves are retained until the next scoring run."""

    def setUp(self):
        self.company = Company.objects.create(name="FB")
        self.source = IngestionSource.objects.create(
            company=self.company,
            name="s",
            base_url="https://x.com",
            scraper_class="FakeScraper",
        )
        self.user = User.objects.create_user(email="fb@x.com", password="x")
        self.profile = CandidateProfile.objects.create(user=self.user)

        def _job(external_id, is_active):
            return Job.objects.create(
                company=self.company,
                source=self.source,
                external_id=external_id,
                title=f"Job {external_id}",
                description="d",
                application_url=f"https://x.com/{external_id}",
                is_active=is_active,
            )

        self.active_job = _job("a1", True)
        self.inactive_job = _job("i1", False)
        # Inactive job has the HIGHER score — without the is_active
        # filter it would rank first.
        _score(self.profile, self.active_job, "0.6000")
        _score(self.profile, self.inactive_job, "0.9000")

    def test_top_match_scores_excludes_inactive(self):
        ranked = top_match_scores(self.profile)
        job_ids = [ms.job_id for ms in ranked]
        self.assertIn(self.active_job.id, job_ids)
        self.assertNotIn(self.inactive_job.id, job_ids)
        # Rows are retained, not deleted.
        self.assertEqual(MatchScore.objects.filter(candidate=self.profile).count(), 2)

    def test_match_score_for_returns_none_for_inactive(self):
        self.assertIsNone(match_score_for(self.profile.id, self.inactive_job.id))
        # Active job still resolves.
        ms = match_score_for(self.profile.id, self.active_job.id)
        self.assertIsNotNone(ms)
        self.assertEqual(ms.job_id, self.active_job.id)

    def test_deterministic_ordering_preserved(self):
        ranked = top_match_scores(self.profile)
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0].job_id, self.active_job.id)
