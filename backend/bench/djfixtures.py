"""Database fixture builder for DB/cache benchmark suites.

Creates a self-contained fixture (company, source, skills, jobs,
candidate) tagged for later cleanup. NOTHING created here survives the
benchmark run: ``cleanup_fixture`` deletes every row it made, and the
cache suite additionally removes the Redis keys it populated.

Job rows are created via ``bulk_create`` (setup is untimed); the timed
code under measurement is always the real production path
(``compute_and_persist_matches`` / ``score_candidate_for_jobs`` /
``cache_service``), never a reimplementation.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from django.contrib.auth import get_user_model

from api.models import (
    CandidateProfile,
    CandidateSkill,
    Company,
    IngestionSource,
    Job,
    JobSkill,
    Skill,
)
from bench.workloads import GeneratedWorkload, WorkloadSpec, generate_workload

User = get_user_model()

JOB_HASH_PREFIX = "bench-"


@dataclass
class DbFixture:
    """Everything a DB-backed benchmark needs, plus cleanup handles."""

    tag: str
    company: Company
    source: IngestionSource
    profile: CandidateProfile
    jobs: list[Job]
    workload: GeneratedWorkload
    skill_ids: dict[str, int]


def _ensure_skills(names: set[str]) -> dict[str, int]:
    """get_or_create Skill rows; returns name -> id. Shared vocabulary —
    rows are NOT deleted on cleanup (reference data, may pre-exist)."""
    ids: dict[str, int] = {}
    for name in sorted(names):
        skill, _ = Skill.objects.get_or_create(
            name=name, defaults={"category": "benchmark"}
        )
        ids[name] = skill.id
    return ids


def build_fixture(
    spec: WorkloadSpec,
    *,
    job_overrides: dict | None = None,
) -> DbFixture:
    """Persist a synthetic workload as ORM rows. Untimed setup."""
    tag = f"bench-{uuid.uuid4().hex[:12]}"
    workload = generate_workload(spec)

    company = Company.objects.create(name=f"BenchCo {tag}")
    source = IngestionSource.objects.create(
        company=company,
        name=f"bench source {tag}",
        source_type="career_page",
        base_url=f"https://bench-{tag}.example.com",
        scraper_class="BenchFixtureScraper",
    )

    # Collect every skill name used by jobs AND the candidate.
    job_skill_names: set[str] = set()
    for _, job_input in workload.jobs:
        job_skill_names.update(job_input.skills)
    cand = workload.candidates[0]
    cand_skill_names = set(cand.skills)
    skill_ids = _ensure_skills(job_skill_names | cand_skill_names)

    # Candidate: user + profile + CandidateSkill rows.
    user = User.objects.create_user(
        email=f"{tag}@bench.example.com", password="bench-not-a-secret"
    )
    profile = CandidateProfile.objects.create(
        user=user,
        total_experience_years=(
            Decimal(str(cand.total_experience_years))
            if cand.total_experience_years is not None
            else None
        ),
        extracted_domain_keywords=list(cand.domain_keywords),
    )
    CandidateSkill.objects.bulk_create(
        [
            CandidateSkill(candidate=profile, skill_id=skill_ids[name])
            for name in sorted(cand_skill_names)
        ]
    )

    # Jobs + JobSkill rows. JobInput has no title/description — the DB
    # columns are NOT NULL, so fixture text is synthetic filler.
    jobs: list[Job] = []
    overrides = job_overrides or {}
    job_rows = [
        Job(
            source=source,
            company=company,
            external_id=f"{tag}-{job_id}",
            title=f"Bench Job {job_id}",
            description="Synthetic benchmark job description.",
            application_url=f"https://bench-{tag}.example.com/jobs/{job_id}",
            job_hash=f"{JOB_HASH_PREFIX}{tag}-{job_id}",
            is_active=True,
            experience_min_years=(
                Decimal(str(job_input.experience_min_years))
                if job_input.experience_min_years is not None
                else None
            ),
            experience_max_years=(
                Decimal(str(job_input.experience_max_years))
                if job_input.experience_max_years is not None
                else None
            ),
            domain_keywords=list(job_input.domain_keywords),
            **overrides,
        )
        for job_id, job_input in workload.jobs
    ]
    Job.objects.bulk_create(job_rows, batch_size=1000)
    # bulk_create populates PKs on Postgres.
    jobskill_rows = [
        JobSkill(job=job, skill_id=skill_ids[name])
        for job, (_, job_input) in zip(job_rows, workload.jobs, strict=True)
        for name in job_input.skills
        if name in skill_ids
    ]
    JobSkill.objects.bulk_create(jobskill_rows, batch_size=1000)

    # Re-fetch with skills prefetched for convenience of callers that
    # need ORM instances (the timed path re-queries anyway).
    jobs = list(Job.objects.filter(pk__in=[j.pk for j in job_rows]).order_by("id"))

    return DbFixture(
        tag=tag,
        company=company,
        source=source,
        profile=profile,
        jobs=jobs,
        workload=workload,
        skill_ids=skill_ids,
    )


def purge_match_cache_keys(candidate_ids: list[int]) -> None:
    """Best-effort removal of match-cache keys for benchmark profiles.

    ``compute_and_persist_matches`` populates ``match:{uid}:*`` payloads
    post-commit; without this, every DB benchmark run would leave
    thousands of 24h-TTL keys behind. Django's RedisCache prefixes keys
    (``:1:match:...``), so globs match the full stored key. Failures are
    swallowed — cache cleanup must never mask a benchmark result.
    """
    try:
        import redis
        from django.conf import settings

        location = settings.CACHES["default"].get("LOCATION", "")
        client = redis.Redis.from_url(str(location))
        for cid in candidate_ids:
            for pattern in (
                f"*:match:{cid}:*",
                f"*:match:cgen:{cid}",
                f"*:match:epoch:{cid}",
            ):
                for key in client.scan_iter(match=pattern):
                    client.delete(key)
    except Exception:  # noqa: BLE001 - best-effort cleanup
        pass


def cleanup_fixture(fixture: DbFixture) -> None:
    """Delete every row created by ``build_fixture``. Order respects
    FK constraints; MatchScore/JobSkill/CandidateSkill cascade from
    their parents but are deleted explicitly for clarity."""
    from api.models import MatchScore

    profile_ids = [fixture.profile.id]
    job_ids = [j.id for j in fixture.jobs]
    MatchScore.objects.filter(candidate_id__in=profile_ids).delete()
    JobSkill.objects.filter(job_id__in=job_ids).delete()
    Job.objects.filter(pk__in=job_ids).delete()
    CandidateSkill.objects.filter(candidate_id__in=profile_ids).delete()
    CandidateProfile.objects.filter(pk__in=profile_ids).delete()
    User.objects.filter(email=f"{fixture.tag}@bench.example.com").delete()
    IngestionSource.objects.filter(pk=fixture.source.id).delete()
    Company.objects.filter(pk=fixture.company.id).delete()
    purge_match_cache_keys(profile_ids)
