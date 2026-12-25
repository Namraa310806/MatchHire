"""Shared helpers for Phase 4.2 durable-matching tests."""

import uuid

from api.ingestion.record import JobRecord
from api.models import (
    CandidateProfile,
    Company,
    IngestionSource,
    Skill,
    User,
)


def make_company(name: str | None = None) -> Company:
    company: Company = Company.objects.create(name=name or f"Co-{uuid.uuid4().hex[:8]}")
    return company


def make_source(company: Company | None = None, **over) -> IngestionSource:
    company = company or make_company()
    base = {
        "company": company,
        "name": f"src-{uuid.uuid4().hex[:6]}",
        "source_type": "career_page",
        "base_url": "https://example.com",
        "scraper_class": "FakeScraper",
    }
    base.update(over)
    source: IngestionSource = IngestionSource.objects.create(**base)
    return source


def make_skill(name: str, category: str = "test") -> Skill:
    result: tuple[Skill, bool] = Skill.objects.get_or_create(
        name=name, defaults={"category": category}
    )
    return result[0]


def make_profile(email: str | None = None) -> CandidateProfile:
    user = User.objects.create_user(
        email=email or f"p-{uuid.uuid4().hex[:8]}@x.com", password="x"
    )
    profile: CandidateProfile = CandidateProfile.objects.create(user=user)
    return profile


def make_record(source, company, **over) -> JobRecord:
    base = {
        "source_id": source.id,
        "company_id": company.id,
        "external_id": f"j-{uuid.uuid4().hex[:8]}",
        "title": "Backend Engineer",
        "description": "We need Python and Django for a fintech platform.",
        "requirements": None,
        "location": "Bangalore",
        "application_url": f"https://example.com/jobs/{uuid.uuid4().hex[:8]}",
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


def corpus_generation() -> int:
    from api.models import MatchCorpusState

    state = MatchCorpusState.objects.filter(pk=1).first()
    return state.generation if state else 0


def candidate_work(profile_id: int):
    from api.models import CandidateMatchWork

    return CandidateMatchWork.objects.filter(candidate_id=profile_id).first()


def empty_stats() -> dict:
    """Stats dict shaped like ``matching_work.drain_available_work``."""
    return {
        "candidate_rows_claimed": 0,
        "corpus_candidates_processed": 0,
        "corpus_batches": 0,
        "batches": 0,
        "recomputed": 0,
        "failed": 0,
        "stale": 0,
    }
