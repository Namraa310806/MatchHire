"""Phase 4.1 tests: ingest_jobs command uses the shared source lock."""

from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase

from api.management.commands import ingest_jobs
from api.models import Company, IngestionSource
from api.tasks import SourceLockError

CMD = "api.management.commands.ingest_jobs"


class IngestJobsLockBase(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="LockCo")
        self.source = IngestionSource.objects.create(
            company=self.company,
            name="lock_source",
            base_url="https://x.com/jobs",
            scraper_class="FakeScraper",
            is_active=True,
        )
        self.scraper = Mock()
        self.scraper.fetch.return_value = [
            {"external_id": "j1", "title": "T", "description": "d"}
        ]
        self.batch_result = SimpleNamespace(
            jobs_processed=1,
            jobs_created=1,
            jobs_updated=0,
            jobs_skipped=0,
            validation_errors=[],
            skill_associations_created=0,
        )

    def _call(self, *args, lock_return="token", lock_error=None):
        out, err = StringIO(), StringIO()
        acquire = (
            Mock(side_effect=lock_error)
            if lock_error
            else Mock(return_value=lock_return)
        )
        release = Mock(return_value=True)
        with (
            patch(f"{CMD}.Redis"),
            patch(f"{CMD}.acquire_source_lock", acquire),
            patch(f"{CMD}.release_source_lock", release),
            patch(
                "api.ingestion.scraper_registry.load_scraper", return_value=self.scraper
            ),
            patch(f"{CMD}.process_batch", return_value=self.batch_result) as pb,
        ):
            call_command(
                "ingest_jobs", "--source", "lock_source", *args, stdout=out, stderr=err
            )
        return out.getvalue(), err.getvalue(), acquire, release, pb


class TestIngestJobsSourceLock(IngestJobsLockBase):
    def test_real_run_acquires_and_releases_lock(self):
        out, err, acquire, release, pb = self._call()
        acquire.assert_called_once()
        args = acquire.call_args.args
        self.assertEqual(args[0], self.source.id)
        release.assert_called_once_with(
            self.source.id, acquire.call_args.args[1], "token"
        )
        pb.assert_called_once()
        self.assertIn("Acquired ingestion lock", out)

    def test_dry_run_skips_lock(self):
        out, err, acquire, release, pb = self._call("--dry-run")
        acquire.assert_not_called()
        release.assert_not_called()
        pb.assert_called_once()
        self.assertEqual(pb.call_args.kwargs["dry_run"], True)

    def test_contention_aborts_without_processing(self):
        out, err, acquire, release, pb = self._call(lock_return=None)
        self.assertIn("already being ingested", err)
        pb.assert_not_called()
        release.assert_not_called()

    def test_redis_failure_aborts_safely(self):
        out, err, acquire, release, pb = self._call(
            lock_error=SourceLockError("redis down")
        )
        self.assertIn("Could not acquire ingestion lock", err)
        pb.assert_not_called()
        release.assert_not_called()

    def test_lock_released_when_ingestion_raises(self):
        out, err = StringIO(), StringIO()
        acquire = Mock(return_value="tok")
        release = Mock(return_value=True)
        with (
            patch(f"{CMD}.Redis"),
            patch(f"{CMD}.acquire_source_lock", acquire),
            patch(f"{CMD}.release_source_lock", release),
            patch(
                "api.ingestion.scraper_registry.load_scraper", return_value=self.scraper
            ),
            patch.object(
                ingest_jobs.Command,
                "_run_ingestion",
                side_effect=RuntimeError("pipeline exploded"),
            ),
        ):
            with self.assertRaises(RuntimeError):
                call_command(
                    "ingest_jobs", "--source", "lock_source", stdout=out, stderr=err
                )
        release.assert_called_once_with(
            self.source.id, acquire.call_args.args[1], "tok"
        )
