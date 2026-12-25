"""Backfill Job.domain_keywords for existing jobs (Phase 4 Gate 4).

Recomputes canonical domain keywords from each job's title,
description, and requirements using the shared Phase 3A extractor —
the same code path used by the ingestion pipeline, so results are
identical to what new ingestion would produce.

Idempotent: extraction is deterministic, so re-running only writes
rows whose stored value differs. ``--dry-run`` (default) reports what
would change without writing; ``--commit`` applies.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from api import cache_service, matching_work
from api.extraction.domain_keywords import extract_domain_keywords
from api.models import Job


def extract_job_keywords(job: Job) -> list[str]:
    """Canonical domain keywords for a Job row (title+desc+requirements)."""
    text = "\n".join(
        part for part in (job.title, job.description, job.requirements) if part
    )
    return [m.keyword for m in extract_domain_keywords(text)]


class Command(BaseCommand):
    help = "Backfill domain_keywords on existing Job rows (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Apply changes (default is dry-run)",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Limit number of jobs to process",
        )

    def handle(self, *args, **options):
        commit = options["commit"]
        limit = options["limit"]

        qs = Job.objects.order_by("id")
        if limit is not None:
            qs = qs[:limit]

        scanned = changed = 0
        updates: list[Job] = []
        for job in qs.iterator():
            scanned += 1
            keywords = extract_job_keywords(job)
            if list(job.domain_keywords or []) != keywords:
                changed += 1
                if commit:
                    job.domain_keywords = keywords
                    updates.append(job)

        if commit and updates:
            with transaction.atomic():
                Job.objects.bulk_update(updates, ["domain_keywords"])
            # domain_keywords feed job-list filters and the match
            # keyword_overlap signal — invalidate after commit, and mark
            # the corpus dirty so MatchScore rows are recomputed.
            cache_service.invalidate_job_caches()
            matching_work.mark_job_corpus_dirty()

        verb = "updated" if commit else "would update"
        self.stdout.write(
            f"{verb} {changed} of {scanned} job(s) "
            f"({'committed' if commit else 'dry-run; pass --commit to apply'})"
        )
