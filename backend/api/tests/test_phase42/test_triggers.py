"""Phase 4.2 tests: matching-relevant triggers create durable work."""

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib import admin as django_admin
from django.test import TestCase

from api import matching_work
from api.admin import (
    CandidateProfileAdmin,
    WorkExperienceAdmin,
)
from api.evidence import link_skill, remove_source_evidence, replace_source_evidence
from api.extraction import DomainKeywordMatch, ExperienceEstimate
from api.ingestion.persistence import bulk_upsert_jobs
from api.models import (
    CandidateMatchWork,
    CandidateProfile,
    MatchCorpusState,
    User,
    WorkExperience,
)
from api.resume.services import persist_resume_extraction
from api.tests.test_phase42.helpers import (
    candidate_work,
    corpus_generation,
    make_company,
    make_profile,
    make_record,
    make_skill,
    make_source,
)


def _state() -> MatchCorpusState | None:
    state: MatchCorpusState | None = MatchCorpusState.objects.filter(pk=1).first()
    return state


class TestJobCorpusTriggers(TestCase):
    def setUp(self):
        self.company = make_company()
        self.source = make_source(self.company)
        make_skill("Python")
        make_skill("Django")

    def _ingest(self, **over):
        record = make_record(self.source, self.company, **over)
        return bulk_upsert_jobs([record]), record

    def test_new_job_marks_corpus_dirty(self):
        result, _ = self._ingest(external_id="j1")
        self.assertTrue(result.matching_corpus_changed)
        self.assertEqual(corpus_generation(), 1)

    def test_identical_reingest_creates_no_work(self):
        over = {"external_id": "j1", "application_url": "https://e.com/j1"}
        self._ingest(**over)
        result, _ = self._ingest(**over)
        self.assertFalse(result.matching_corpus_changed)
        self.assertEqual(result.jobs_updated, 0)
        self.assertEqual(corpus_generation(), 1)

    def test_nonmatching_update_creates_no_work(self):
        over = {"external_id": "j1", "application_url": "https://e.com/j1"}
        self._ingest(**over)
        # Location is in the content hash (so the row IS updated) but is
        # not a matcher input — no dirty work may be created.
        result, _ = self._ingest(location="Hyderabad", **over)
        self.assertEqual(result.jobs_updated, 1)
        self.assertFalse(result.matching_corpus_changed)
        self.assertEqual(corpus_generation(), 1)

    def test_matching_update_marks_dirty(self):
        over = {"external_id": "j1", "application_url": "https://e.com/j1"}
        self._ingest(**over)
        # "healthtech" is a domain keyword; "fintech" is not — the
        # keyword_overlap input changes.
        result, _ = self._ingest(
            description="We need Python and Django for a healthtech platform.",
            **over,
        )
        self.assertTrue(result.matching_corpus_changed)
        self.assertEqual(corpus_generation(), 2)

    def test_skill_change_marks_dirty(self):
        over = {"external_id": "j1", "application_url": "https://e.com/j1"}
        self._ingest(skills=["Python"], **over)
        result, _ = self._ingest(skills=["Django"], **over)
        self.assertTrue(result.matching_corpus_changed)
        self.assertEqual(corpus_generation(), 2)

    def test_late_vocabulary_skill_marks_dirty(self):
        # Skill not yet in the canonical vocabulary: ignored at first.
        over = {"external_id": "j1", "application_url": "https://e.com/j1"}
        self._ingest(skills=["NewLang"], **over)
        self.assertEqual(corpus_generation(), 1)
        # Vocabulary grows; identical record now yields a JobSkill row.
        make_skill("NewLang")
        result, _ = self._ingest(skills=["NewLang"], **over)
        self.assertFalse(result.jobs_updated)  # same hash path
        self.assertTrue(result.matching_corpus_changed)
        self.assertEqual(corpus_generation(), 2)

    def test_multiple_changes_coalesce_to_one_row(self):
        self._ingest(external_id="j1")
        self._ingest(external_id="j2")
        self.assertEqual(_state().generation, 2)
        self.assertEqual(MatchCorpusState.objects.count(), 1)

    def test_dispatch_deferred_to_commit(self):
        with patch("api.tasks.drain_match_work") as mock_task:
            with self.captureOnCommitCallbacks(execute=True):
                matching_work.mark_job_corpus_dirty()
            mock_task.apply_async.assert_called_once_with(queue="match_queue")

    def test_mark_inside_rolled_back_transaction_loses_work(self):
        from django.db import transaction

        try:
            with transaction.atomic():
                self._ingest(external_id="j1")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        self.assertIsNone(_state())


class TestCandidateTriggers(TestCase):
    def setUp(self):
        self.profile = make_profile()
        self.py = make_skill("Python")
        self.django = make_skill("Django")

    def test_link_skill_marks_candidate_dirty(self):
        link_skill(self.profile, self.py, source="manual", detail={})
        work = candidate_work(self.profile.pk)
        self.assertIsNotNone(work)
        self.assertEqual(work.generation, 1)
        self.assertEqual(work.acked_generation, 0)

    def test_relink_does_not_mark_again(self):
        link_skill(self.profile, self.py, source="manual", detail={})
        link_skill(self.profile, self.py, source="manual", detail={})
        work = candidate_work(self.profile.pk)
        self.assertEqual(work.generation, 1)

    def test_evidence_for_already_linked_skill_no_mark(self):
        link_skill(self.profile, self.py, source="manual", detail={})
        work = candidate_work(self.profile.pk)
        work.delete()
        # Second source evidence for the same skill: merged set
        # unchanged -> no new dirty generation.
        link_skill(self.profile, self.py, source="resume", detail={})
        work = candidate_work(self.profile.pk)
        self.assertIsNone(work)

    def test_replace_source_evidence_marks_only_on_change(self):
        replace_source_evidence(
            self.profile, "github", [(self.py, {"origins": ["r1"]})]
        )
        self.assertEqual(candidate_work(self.profile.pk).generation, 1)
        # Identical set -> no new generation.
        replace_source_evidence(
            self.profile, "github", [(self.py, {"origins": ["r2"]})]
        )
        self.assertEqual(candidate_work(self.profile.pk).generation, 1)
        # Grown set -> bump.
        replace_source_evidence(
            self.profile,
            "github",
            [(self.py, {}), (self.django, {})],
        )
        self.assertEqual(candidate_work(self.profile.pk).generation, 2)

    def test_remove_source_evidence_marks_on_shrink(self):
        replace_source_evidence(
            self.profile,
            "github",
            [(self.py, {}), (self.django, {})],
        )
        self.assertEqual(candidate_work(self.profile.pk).generation, 1)
        # Removing github evidence drops both skills -> mark.
        remove_source_evidence(self.profile, "github")
        self.assertEqual(candidate_work(self.profile.pk).generation, 2)
        # Removing an already-empty source changes nothing -> no mark.
        remove_source_evidence(self.profile, "github")
        self.assertEqual(candidate_work(self.profile.pk).generation, 2)

    def test_resume_persist_marks_on_field_change(self):
        persist_resume_extraction(
            self.profile,
            [],
            [DomainKeywordMatch(keyword="Fintech")],
            ExperienceEstimate(total_years=None, confidence="none", methodology="t"),
        )
        work = candidate_work(self.profile.pk)
        self.assertIsNotNone(work)
        first_gen = work.generation
        # Identical re-persist: no new generation.
        persist_resume_extraction(
            self.profile,
            [],
            [DomainKeywordMatch(keyword="Fintech")],
            ExperienceEstimate(total_years=None, confidence="none", methodology="t"),
        )
        work.refresh_from_db()
        self.assertEqual(work.generation, first_gen)
        # Changed keywords -> bump.
        persist_resume_extraction(
            self.profile,
            [],
            [DomainKeywordMatch(keyword="Healthtech")],
            ExperienceEstimate(total_years=None, confidence="none", methodology="t"),
        )
        work.refresh_from_db()
        self.assertEqual(work.generation, first_gen + 1)

    def test_resume_persist_experience_marks(self):
        persist_resume_extraction(
            self.profile,
            [],
            [],
            ExperienceEstimate(total_years=2.0, confidence="low", methodology="t"),
        )
        self.assertIsNotNone(candidate_work(self.profile.pk))

    def test_candidate_dispatch_on_commit(self):
        with patch("api.tasks.drain_match_work") as mock_task:
            with self.captureOnCommitCallbacks(execute=True):
                matching_work.mark_candidate_dirty(self.profile.pk)
            mock_task.apply_async.assert_called_once_with(queue="match_queue")


class TestAdminTriggers(TestCase):
    def setUp(self):
        self.profile = make_profile()
        self.ma = CandidateProfileAdmin(CandidateProfile, django_admin.site)
        self.exp_ma = WorkExperienceAdmin(WorkExperience, django_admin.site)

    def test_matching_field_edit_marks_dirty(self):
        form = SimpleNamespace(changed_data={"total_experience_years"})
        self.ma.save_model(None, self.profile, form, change=True)
        self.assertIsNotNone(candidate_work(self.profile.pk))

    def test_nonmatching_field_edit_no_mark(self):
        form = SimpleNamespace(changed_data={"location", "phone"})
        self.ma.save_model(None, self.profile, form, change=True)
        self.assertIsNone(candidate_work(self.profile.pk))

    def test_work_experience_save_marks_dirty(self):
        exp = WorkExperience.objects.create(
            candidate=self.profile, company_name="Acme", role="Intern"
        )
        self.exp_ma.save_model(None, exp, SimpleNamespace(), change=True)
        self.assertIsNotNone(candidate_work(self.profile.pk))

    def test_work_experience_delete_marks_dirty(self):
        exp = WorkExperience.objects.create(
            candidate=self.profile, company_name="Acme", role="Intern"
        )
        self.exp_ma.delete_model(None, exp)
        self.assertIsNotNone(candidate_work(self.profile.pk))


class TestProfileCreationTriggers(TestCase):
    """Every production CandidateProfile creation path must leave
    durable matching work — even with a clean corpus and an empty
    profile (no resume, no skills)."""

    def test_signup_creates_candidate_work_with_clean_corpus(self):
        from rest_framework.test import APIClient

        client = APIClient()
        response = client.post(
            "/api/auth/register/",
            {"email": "new@example.com", "password": "Str0ng!Pass"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        profile = CandidateProfile.objects.get(user__email="new@example.com")
        work = candidate_work(profile.pk)
        self.assertIsNotNone(work)
        self.assertEqual(work.generation, 1)
        self.assertEqual(work.acked_generation, 0)
        # Corpus untouched — candidate work stands alone.
        self.assertEqual(corpus_generation(), 0)

    def test_admin_creation_marks_dirty(self):
        user = User.objects.create_user(email="adminnew@x.com", password="x")
        profile = CandidateProfile(user=user)
        ma = CandidateProfileAdmin(CandidateProfile, django_admin.site)
        ma.save_model(None, profile, SimpleNamespace(), change=False)
        self.assertIsNotNone(candidate_work(profile.pk))

    def test_admin_creation_does_not_invalidate_caches(self):
        # A new pk has no cached matches; invalidation is for edits.
        user = User.objects.create_user(email="adminnew2@x.com", password="x")
        profile = CandidateProfile(user=user)
        ma = CandidateProfileAdmin(CandidateProfile, django_admin.site)
        with patch("api.admin.cache_service.invalidate_candidate_matches") as inv:
            ma.save_model(None, profile, SimpleNamespace(), change=False)
        inv.assert_not_called()
        self.assertIsNotNone(candidate_work(profile.pk))

    def test_resume_lazy_profile_creation_marks_dirty(self):
        from api.resume import views as resume_views

        user = User.objects.create_user(email="lazy-r@x.com", password="x")
        profile = resume_views._get_profile(user)
        work = candidate_work(profile.pk)
        self.assertIsNotNone(work)
        self.assertEqual(work.generation, 1)
        # Existing profile: no additional generation.
        resume_views._get_profile(user)
        work.refresh_from_db()
        self.assertEqual(work.generation, 1)

    def test_github_lazy_profile_creation_marks_dirty(self):
        from api.github import views as github_views

        user = User.objects.create_user(email="lazy-g@x.com", password="x")
        profile = github_views._get_profile(user)
        work = candidate_work(profile.pk)
        self.assertIsNotNone(work)
        self.assertEqual(work.generation, 1)
        github_views._get_profile(user)
        work.refresh_from_db()
        self.assertEqual(work.generation, 1)

    def test_seed_marks_each_new_profile(self):
        from django.core.management import call_command
        from django.test import override_settings

        # Mock link_skill so the ONLY marks are the creation marks —
        # proves profile creation itself produces durable work.
        with (
            override_settings(DEBUG=True),
            patch("api.management.commands.seed_dev_data.link_skill"),
        ):
            call_command("seed_dev_data")
        profiles = list(CandidateProfile.objects.all())
        self.assertGreaterEqual(len(profiles), 2)
        for profile in profiles:
            work = candidate_work(profile.pk)
            self.assertIsNotNone(work)
            self.assertEqual(work.generation, 1)


class TestCoalescing(TestCase):
    def test_repeated_marks_bump_single_row(self):
        profile = make_profile()
        py = make_skill("Python")
        link_skill(profile, py, source="manual", detail={})
        link_skill(profile, make_skill("Go"), source="manual", detail={})
        work = candidate_work(profile.pk)
        self.assertEqual(CandidateMatchWork.objects.count(), 1)
        self.assertEqual(work.generation, 2)

    def test_candidate_and_corpus_work_independent(self):
        profile = make_profile()
        link_skill(profile, make_skill("Python"), source="manual", detail={})
        company = make_company()
        source = make_source(company)
        bulk_upsert_jobs([make_record(source, company, external_id="j1")])
        self.assertEqual(candidate_work(profile.pk).generation, 1)
        self.assertEqual(corpus_generation(), 1)
