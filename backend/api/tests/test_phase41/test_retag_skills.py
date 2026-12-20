"""Phase 4.1 tests: retag_skills cache invalidation and job_hash contract."""

from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from api import cache_service
from api.models import Company, IngestionSource, Job, JobSkill, Skill


def _skill(name: str) -> Skill:
    skill: Skill = Skill.objects.create(name=name, category="programming")
    return skill


class RetagSkillsBase(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="RetagCo")
        self.source = IngestionSource.objects.create(
            company=self.company,
            name="s",
            base_url="https://x.com",
            scraper_class="FakeScraper",
        )
        self.job = Job.objects.create(
            company=self.company,
            source=self.source,
            external_id="r1",
            title="Engineer",
            description="Python role.",
            application_url="https://x.com/j/r1",
            job_hash="content-hash-1",
        )
        # Existing stored skills: Django only.
        self.django = _skill("Django")
        JobSkill.objects.create(job=self.job, skill=self.django, is_required=True)
        # Skills the extractor will "find".
        self.python = _skill("Python")
        _skill("Go")

    def _run(self, canonical_names, *args, **kwargs):
        matches = [SimpleNamespace(canonical_name=n) for n in canonical_names]
        dictionary = SimpleNamespace(version=1, total_skills=0, total_aliases=0)
        out = StringIO()
        with (
            patch(
                "api.management.commands.retag_skills.extract_skills",
                return_value=matches,
            ),
            patch(
                "api.management.commands.retag_skills.get_skills_dictionary",
                return_value=dictionary,
            ),
            patch.object(cache_service, "invalidate_job_caches") as inv,
        ):
            call_command("retag_skills", *args, stdout=out, **kwargs)
        return out.getvalue(), inv


class TestRetagSkillsInvalidation(RetagSkillsBase):
    def test_commit_with_changes_invalidates_job_caches(self):
        out, inv = self._run(["Python"], commit=True)
        inv.assert_called_once_with()
        names = set(
            JobSkill.objects.filter(job=self.job).values_list("skill__name", flat=True)
        )
        self.assertEqual(names, {"Python"})
        self.assertIn("Changes applied successfully", out)

    def test_dry_run_does_not_invalidate_or_write(self):
        out, inv = self._run(["Python"])  # default is dry-run
        inv.assert_not_called()
        names = set(
            JobSkill.objects.filter(job=self.job).values_list("skill__name", flat=True)
        )
        self.assertEqual(names, {"Django"})
        self.assertIn("DRY-RUN", out)

    def test_unchanged_skills_do_not_invalidate(self):
        # Extractor returns exactly the stored skill set.
        out, inv = self._run(["Django"], commit=True)
        inv.assert_not_called()
        self.assertIn("Unchanged: 1", out)

    def test_rollback_does_not_invalidate(self):
        matches = [SimpleNamespace(canonical_name="Python")]
        dictionary = SimpleNamespace(version=1, total_skills=0, total_aliases=0)
        out = StringIO()
        with (
            patch(
                "api.management.commands.retag_skills.extract_skills",
                return_value=matches,
            ),
            patch(
                "api.management.commands.retag_skills.get_skills_dictionary",
                return_value=dictionary,
            ),
            patch.object(
                JobSkill.objects, "bulk_create", side_effect=RuntimeError("boom")
            ),
            patch.object(cache_service, "invalidate_job_caches") as inv,
        ):
            call_command("retag_skills", commit=True, stdout=out)
        inv.assert_not_called()
        # Per-job transaction rolled back: Django skill row still present.
        names = set(
            JobSkill.objects.filter(job=self.job).values_list("skill__name", flat=True)
        )
        self.assertEqual(names, {"Django"})
        self.assertIn("Errors: 1", out.getvalue())

    def test_job_hash_not_modified_by_retag(self):
        self._run(["Python"], commit=True)
        self.job.refresh_from_db()
        # job_hash fingerprints source-record content, not derived
        # JobSkill rows; retag must not rewrite it.
        self.assertEqual(self.job.job_hash, "content-hash-1")
