"""Shared helpers for Phase 5A candidate API tests."""

import uuid
from decimal import Decimal

from rest_framework.test import APIClient

from api.models import (
    CandidateProfile,
    Company,
    IngestionSource,
    Job,
    JobSkill,
    MatchScore,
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
        "base_url": f"https://example.com/{uuid.uuid4().hex[:8]}",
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


def make_job(company: Company | None = None, **over) -> Job:
    company = company or make_company()
    source = over.pop("source", None) or make_source(company=company)
    base = {
        "source": source,
        "company": company,
        "external_id": f"j-{uuid.uuid4().hex[:8]}",
        "title": "Backend Engineer",
        "description": "Build APIs with Python and Django.",
        "requirements": "Python, Django",
        "location": "Bangalore",
        "remote_type": None,
        "role_type": "full-time",
        "experience_min_years": None,
        "experience_max_years": None,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": "INR",
        "application_url": f"https://example.com/jobs/{uuid.uuid4().hex[:8]}",
        "posted_date": None,
        "is_active": True,
        "is_sponsored": False,
        "sponsored_boost": None,
    }
    base.update(over)
    job: Job = Job.objects.create(**base)
    return job


def add_job_skill(job: Job, skill_name: str, is_required: bool = True) -> Skill:
    skill = make_skill(skill_name)
    JobSkill.objects.create(job=job, skill=skill, is_required=is_required)
    return skill


def make_user(email: str | None = None) -> User:
    user: User = User.objects.create_user(
        email=email or f"u-{uuid.uuid4().hex[:8]}@x.com", password="x"
    )
    return user


def make_profile(user: User | None = None) -> CandidateProfile:
    user = user or make_user()
    profile: CandidateProfile = CandidateProfile.objects.create(user=user)
    return profile


def auth_client(profile: CandidateProfile) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=profile.user)
    return client


def make_match(
    profile: CandidateProfile,
    job: Job,
    base: str = "0.5000",
    final: str | None = None,
    skill: str | None = "0.5000",
    experience: str | None = "0.5000",
    keyword: str | None = "0.5000",
) -> MatchScore:
    final = final if final is not None else base
    match: MatchScore = MatchScore.objects.create(
        candidate=profile,
        job=job,
        base_score=Decimal(base),
        final_score=Decimal(final),
        skill_similarity=Decimal(skill) if skill is not None else None,
        experience_match=Decimal(experience) if experience is not None else None,
        keyword_overlap=Decimal(keyword) if keyword is not None else None,
    )
    return match
