"""Gate 4 tests: domain keywords, batch equivalence, persistence, task."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from api.ingestion.persistence import bulk_upsert_jobs
from api.ingestion.record import JobRecord
from api.matching import match
from api.matching_service import (
    candidate_input_for,
    compute_and_persist_matches,
    eligible_jobs,
    job_input_for,
    score_candidate_for_jobs,
)
from api.models import (
    CandidateProfile,
    CandidateSkill,
    Company,
    IngestionSource,
    Job,
    MatchScore,
    Skill,
)
from api.tasks import compute_matches

User = get_user_model()


def make_record(source, company, **over):
    base = {
        "source_id": source.id,
        "company_id": company.id,
        "external_id": "j1",
        "title": "Backend Engineer",
        "description": "We need Python and Django for a fintech platform.",
        "requirements": None,
        "location": "Bangalore",
        "application_url": "https://acme.com/jobs/j1",
        "posted_date": None,
        "remote_type": None,
        "role_type": None,
        "experience_min_years": None,
        "experience_max_years": None,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": "INR",
        "skills": ["Python"],
        "required_yoe": None,
    }
    base.update(over)
    return JobRecord(**base)


class Gate4Base(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Acme")
        self.source = IngestionSource.objects.create(
            company=self.company,
            name="Career Page",
            source_type="career_page",
            base_url="https://acme.com",
            scraper_class="FakeScraper",
        )
        for name in ("Python", "Django", "React", "Kubernetes"):
            Skill.objects.create(name=name, category="programming")
        self.user = User.objects.create_user(email="c@x.com", password="x")
        self.profile = CandidateProfile.objects.create(user=self.user)

    def add_candidate_skill(self, name):
        return CandidateSkill.objects.create(
            candidate=self.profile, skill=Skill.objects.get(name=name)
        )

    def ingest(self, record):
        return bulk_upsert_jobs([record])


class TestJobDomainKeywords(Gate4Base):
    def test_ingestion_extracts_domain_keywords(self):
        self.ingest(make_record(self.source, self.company))
        job = Job.objects.get()
        # "fintech" is in the domain vocabulary; "Python"/"Django" are skills
        self.assertIn("Fintech", job.domain_keywords)
        self.assertNotIn("Python", job.domain_keywords)

    def test_reingestion_updates_keywords(self):
        self.ingest(make_record(self.source, self.company))
        job = Job.objects.get()
        self.assertIn("Fintech", job.domain_keywords)
        # Re-ingest same external_id with different domain text
        self.ingest(
            make_record(
                self.source,
                self.company,
                description="Healthtech platform work.",
            )
        )
        job.refresh_from_db()
        self.assertIn("Healthtech", job.domain_keywords)
        self.assertNotIn("Fintech", job.domain_keywords)

    def test_empty_text_gives_empty_list(self):
        self.ingest(
            make_record(
                self.source,
                self.company,
                title="Engineer",
                description="",
                requirements=None,
            )
        )
        job = Job.objects.get()
        self.assertEqual(job.domain_keywords, [])

    def test_backfill_command_idempotent(self):
        # Simulate pre-migration row: keywords not yet populated
        self.ingest(make_record(self.source, self.company))
        Job.objects.update(domain_keywords=[])
        call_command("backfill_job_domain_keywords", "--commit")
        job = Job.objects.get()
        self.assertIn("Fintech", job.domain_keywords)
        first = list(job.domain_keywords)
        call_command("backfill_job_domain_keywords", "--commit")
        job.refresh_from_db()
        self.assertEqual(list(job.domain_keywords), first)

    def test_backfill_dry_run_writes_nothing(self):
        self.ingest(make_record(self.source, self.company))
        Job.objects.update(domain_keywords=[])
        call_command("backfill_job_domain_keywords")
        self.assertEqual(Job.objects.get().domain_keywords, [])


class TestBatchEquivalence(Gate4Base):
    def _setup_jobs(self):
        self.ingest(
            make_record(
                self.source,
                self.company,
                external_id="a",
                application_url="https://acme.com/jobs/a",
                skills=["Python", "Django"],
            )
        )
        self.ingest(
            make_record(
                self.source,
                self.company,
                external_id="b",
                application_url="https://acme.com/jobs/b",
                description="React frontend role.",
                skills=["React"],
            )
        )

    def test_batch_matches_individual_match(self):
        self._setup_jobs()
        self.add_candidate_skill("Python")
        self.profile.extracted_domain_keywords = ["Fintech"]
        self.profile.total_experience_years = Decimal("1.0")
        self.profile.save()

        vectorizer, scored = score_candidate_for_jobs(self.profile)
        self.assertTrue(vectorizer.is_corpus_fitted)

        cand = candidate_input_for(self.profile)
        for s in scored:
            job = Job.objects.get(pk=s.job_id)
            individual = match(cand, job_input_for(job), vectorizer=vectorizer)
            self.assertEqual(s.result, individual)

    def test_batch_deterministic_order_and_ties(self):
        self._setup_jobs()
        self.add_candidate_skill("Python")
        _, scored1 = score_candidate_for_jobs(self.profile)
        _, scored2 = score_candidate_for_jobs(self.profile)
        self.assertEqual(
            [(s.job_id, s.result.total_score) for s in scored1],
            [(s.job_id, s.result.total_score) for s in scored2],
        )
        # sorted by -total, job_id
        totals = [s.result.total_score for s in scored1]
        self.assertEqual(totals, sorted(totals, reverse=True))

    def test_empty_job_batch(self):
        Job.objects.all().delete()
        _, scored = score_candidate_for_jobs(self.profile)
        self.assertEqual(scored, [])

    def test_candidate_no_skills(self):
        self._setup_jobs()
        _, scored = score_candidate_for_jobs(self.profile)
        self.assertEqual(len(scored), 2)
        for s in scored:
            self.assertEqual(s.result.skill_similarity, 0.0)

    def test_inactive_jobs_excluded(self):
        self._setup_jobs()
        Job.objects.filter(external_id="a").update(is_active=False)
        self.assertEqual(len(eligible_jobs()), 1)
        _, scored = score_candidate_for_jobs(self.profile)
        self.assertEqual(len(scored), 1)

    def test_vectorizer_shared_across_batch(self):
        self._setup_jobs()
        vec, _ = score_candidate_for_jobs(self.profile)
        self.assertEqual(vec.document_count, 2)
        # same instance semantics: term weights consistent
        self.assertEqual(vec.term_weight("Python"), vec.term_weight("Python"))

    def test_missing_experience_stays_none(self):
        self._setup_jobs()
        ci = candidate_input_for(self.profile)
        self.assertIsNone(ci.total_experience_years)


class TestMatchScorePersistence(Gate4Base):
    def _setup(self):
        self.ingest(make_record(self.source, self.company, external_id="a"))
        job = Job.objects.get()
        self.add_candidate_skill("Python")
        return job

    def test_persist_writes_all_components(self):
        job = self._setup()
        result = compute_and_persist_matches(self.profile.id)
        self.assertEqual(result["status"], "completed")
        ms = MatchScore.objects.get(candidate=self.profile, job=job)
        self.assertIsNotNone(ms.skill_similarity)
        self.assertIsNotNone(ms.experience_match)
        self.assertIsNotNone(ms.keyword_overlap)
        self.assertEqual(ms.base_score, ms.final_score)
        self.assertTrue(Decimal("0") <= ms.base_score <= Decimal("1"))

    def test_idempotent_no_duplicates(self):
        job = self._setup()
        compute_and_persist_matches(self.profile.id)
        compute_and_persist_matches(self.profile.id)
        self.assertEqual(
            MatchScore.objects.filter(candidate=self.profile, job=job).count(), 1
        )

    def test_failed_batch_leaves_no_partial_rows(self):
        self._setup()
        with patch(
            "api.matching_service.score_candidate_for_jobs",
            side_effect=RuntimeError("boom"),
        ):
            with pytest.raises(RuntimeError):
                compute_and_persist_matches(self.profile.id)
        self.assertEqual(MatchScore.objects.count(), 0)

    def test_stale_job_rows_deleted(self):
        job = self._setup()
        compute_and_persist_matches(self.profile.id)
        self.assertEqual(MatchScore.objects.count(), 1)
        Job.objects.filter(pk=job.pk).update(is_active=False)
        compute_and_persist_matches(self.profile.id)
        self.assertEqual(MatchScore.objects.count(), 0)

    def test_profile_change_updates_scores(self):
        self._setup()
        compute_and_persist_matches(self.profile.id)
        ms1 = MatchScore.objects.get()
        first = ms1.base_score
        self.add_candidate_skill("Django")
        compute_and_persist_matches(self.profile.id)
        ms2 = MatchScore.objects.get()
        self.assertEqual(ms1.pk, ms2.pk)
        self.assertNotEqual(first, ms2.base_score)

    def test_phantom_job_insert_aborts_with_no_writes(self):
        """A new active Job committed mid-run must abort the batch."""
        self._setup()
        real = __import__(
            "api.matching_service", fromlist=["score_candidate_for_jobs"]
        ).score_candidate_for_jobs
        Job.objects.get()

        def insert_then_score(profile, jobs=None):
            # Simulate ingestion committing a NEW active job after our
            # initial eligible-set read but before persistence.
            Job.objects.create(
                source=self.source,
                company=self.company,
                title="New Role",
                description="x",
                application_url="https://acme.com/jobs/new",
                job_hash="newhash",
                is_active=True,
            )
            return real(profile, jobs)

        with patch(
            "api.matching_service.score_candidate_for_jobs",
            side_effect=insert_then_score,
        ):
            result = compute_and_persist_matches(self.profile.id)
        self.assertEqual(result["status"], "stale")
        self.assertIn("eligible job set", result["reason"])
        self.assertEqual(MatchScore.objects.count(), 0)

    def test_stale_fingerprint_aborts(self):
        self._setup()
        # Simulate inputs changing mid-run: patch fingerprint second call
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
        self.assertEqual(MatchScore.objects.count(), 0)


class TestComputeMatchesTask(Gate4Base):
    def _setup(self):
        self.ingest(make_record(self.source, self.company, external_id="a"))
        job = Job.objects.get()
        self.add_candidate_skill("Python")
        return job

    def test_task_success(self):
        self._setup()
        result = compute_matches.apply(args=[self.profile.id]).get()
        # eager mode returns task return value via .get()
        self.assertIn(result["status"], ("completed", "stale"))
        self.assertEqual(MatchScore.objects.filter(candidate=self.profile).count(), 1)

    def test_task_missing_candidate(self):
        result = compute_matches.apply(args=[999999]).get()
        self.assertEqual(result["status"], "skipped")

    def test_task_idempotent_duplicate_execution(self):
        self._setup()
        compute_matches.apply(args=[self.profile.id]).get()
        compute_matches.apply(args=[self.profile.id]).get()
        self.assertEqual(MatchScore.objects.filter(candidate=self.profile).count(), 1)

    def test_task_failure_retries_then_raises(self):
        self._setup()
        with patch(
            "api.matching_service.compute_and_persist_matches",
            side_effect=RuntimeError("db down"),
        ):
            # Eager mode retries the task max_retries times, then the
            # failure is stored on the result — .get() re-raises it.
            res = compute_matches.apply(args=[self.profile.id])
            self.assertEqual(res.state, "FAILURE")
            with self.assertRaises(RuntimeError):
                res.get()
            # No MatchScore rows may be written by a failed run.
            self.assertEqual(MatchScore.objects.count(), 0)
