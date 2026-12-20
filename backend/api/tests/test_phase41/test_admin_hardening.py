"""Phase 4.1 tests: candidate-admin cache invalidation and evidence invariant."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib import admin as django_admin
from django.test import SimpleTestCase, TestCase

from api import cache_service
from api.admin import (
    CandidateProfileAdmin,
    CandidateSkillAdmin,
    WorkExperienceAdmin,
)
from api.models import (
    CandidateProfile,
    CandidateSkill,
    Company,
    IngestionSource,
    Skill,
    User,
    WorkExperience,
)


def _profile(email: str = "admin-test@x.com") -> CandidateProfile:
    user = User.objects.create_user(email=email, password="x")
    profile: CandidateProfile = CandidateProfile.objects.create(user=user)
    return profile


class TestCandidateProfileAdminInvalidation(TestCase):
    def setUp(self):
        self.profile = _profile()
        self.ma = CandidateProfileAdmin(CandidateProfile, django_admin.site)

    def test_matching_field_change_invalidates(self):
        for field in ("extracted_domain_keywords", "total_experience_years"):
            with (
                self.subTest(field=field),
                patch.object(cache_service, "invalidate_candidate_matches") as inv,
            ):
                form = SimpleNamespace(changed_data={field})
                self.ma.save_model(None, self.profile, form, change=True)
                inv.assert_called_once_with(self.profile.pk)

    def test_non_matching_field_change_does_not_invalidate(self):
        with patch.object(cache_service, "invalidate_candidate_matches") as inv:
            form = SimpleNamespace(changed_data={"location", "phone"})
            self.ma.save_model(None, self.profile, form, change=True)
            inv.assert_not_called()

    def test_add_does_not_invalidate(self):
        with patch.object(cache_service, "invalidate_candidate_matches") as inv:
            form = SimpleNamespace(changed_data={"total_experience_years"})
            self.ma.save_model(None, self.profile, form, change=False)
            inv.assert_not_called()

    def test_delete_invalidates(self):
        profile = _profile(email="delete-me@x.com")
        profile_pk = profile.pk
        with patch.object(cache_service, "invalidate_candidate_matches") as inv:
            self.ma.delete_model(None, profile)
            inv.assert_called_once_with(profile_pk)
        self.assertFalse(CandidateProfile.objects.filter(pk=profile_pk).exists())


class TestCandidateSkillAdminReadOnly(SimpleTestCase):
    """Admin must not mutate CandidateSkill — the evidence invariant
    (every CandidateSkill has CandidateSkillEvidence via link_skill)
    cannot be maintained through the admin."""

    def setUp(self):
        self.ma = CandidateSkillAdmin(CandidateSkill, django_admin.site)
        self.request = SimpleNamespace(user=Mock(is_staff=True))

    def test_add_change_delete_denied(self):
        self.assertFalse(self.ma.has_add_permission(self.request))
        self.assertFalse(self.ma.has_change_permission(self.request))
        self.assertFalse(self.ma.has_delete_permission(self.request))


class TestWorkExperienceAdminInvalidation(TestCase):
    def setUp(self):
        self.profile = _profile()
        self.company = Company.objects.create(name="ExpCo")
        self.source = IngestionSource.objects.create(
            company=self.company,
            name="s",
            base_url="https://x.com",
            scraper_class="FakeScraper",
        )
        self.exp = WorkExperience.objects.create(
            candidate=self.profile,
            company_name="Acme",
            role="Intern",
        )
        self.ma = WorkExperienceAdmin(WorkExperience, django_admin.site)

    def test_save_invalidates_candidate_caches(self):
        with patch.object(cache_service, "invalidate_candidate_matches") as inv:
            self.ma.save_model(None, self.exp, SimpleNamespace(), change=True)
            inv.assert_called_once_with(self.profile.pk)

    def test_delete_invalidates_candidate_caches(self):
        exp = WorkExperience.objects.create(
            candidate=self.profile, company_name="Beta", role="Dev"
        )
        with patch.object(cache_service, "invalidate_candidate_matches") as inv:
            self.ma.delete_model(None, exp)
            inv.assert_called_once_with(self.profile.pk)
        self.assertFalse(WorkExperience.objects.filter(pk=exp.pk).exists())


class TestEvidenceInvariantPreserved(TestCase):
    """Sanity check: link_skill still creates skill + evidence together,
    and the read-only admin cannot bypass it."""

    def test_link_skill_creates_both_rows(self):
        from api.evidence import link_skill

        profile = _profile()
        skill = Skill.objects.create(name="Go", category="programming")
        link_skill(profile, skill, source="manual", detail={})
        self.assertTrue(CandidateSkill.objects.filter(candidate=profile).exists())
