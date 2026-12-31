"""Candidate-facing job discovery and application endpoints (Phase 5A).

Contract (see docs/CANDIDATE_API.md):

- ``GET  /api/jobs/``             paginated eligible-job discovery
- ``GET  /api/jobs/<id>/``        single active job detail
- ``POST /api/jobs/<id>/apply/``  record an application click, return the
  official application URL ingested from the source

All endpoints require authentication (SPEC: job feed is a candidate
permission). Only ``is_active=True`` jobs are ever exposed; inactive or
missing jobs are indistinguishable 404s. No endpoint can create or
modify jobs — the core ingestion invariant is preserved.
"""

import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db.models import Q, Value
from django.db.models.functions import Coalesce
from django.http import Http404
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from api import cache_service
from api.candidate import get_or_create_profile
from api.extraction.skill_extractor import get_skills_dictionary
from api.models import (
    ApplicationClick,
    Job,
)

logger = logging.getLogger(__name__)

_REMOTE_TYPES = {"on-site", "remote", "hybrid"}
_ROLE_TYPES = {"full-time", "internship", "contract"}

_MAX_Q_LENGTH = 200
_MAX_NAME_FILTER_LENGTH = 200
_MAX_SKILLS_TERMS = 20
_MAX_SKILL_TERM_LENGTH = 100
_MAX_MONEY = Decimal("9999999999.99")
_MAX_EXPERIENCE_YEARS = Decimal("99.99")

# Fixed deterministic ordering for discovery: newest posted first,
# undated jobs last, job id ascending as the stable tie-break.
_JOB_ORDERING = (
    Coalesce("posted_date", Value(date.min)).desc(),
    "id",
)


def _decimal_param(raw: str | None, field: str) -> Decimal | None:
    """Parse an optional non-negative decimal query param.

    Returns ``None`` when the param is absent; raises ``ValueError`` on
    malformed or out-of-range input.
    """
    if raw is None or raw == "":
        return None
    try:
        value = Decimal(raw.strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc
    if not value.is_finite() or value < 0 or value > _MAX_MONEY:
        raise ValueError(f"{field} is out of range")
    return value


def _parse_filters(request: Any) -> tuple[dict[str, Any], Q, str | None]:
    """Validate query params into (cache_filters, queryset_filter, error).

    ``cache_filters`` is the canonical, JSON-safe mapping embedded in
    the jobs-list cache identity; ``queryset_filter`` is the Q object
    applied to the Job queryset. Unknown parameters are ignored.
    """
    params = request.query_params
    filters: dict[str, Any] = {}
    conditions = Q(is_active=True)

    q = (params.get("q") or "").strip()
    if q:
        if len(q) > _MAX_Q_LENGTH:
            return {}, Q(), "q is too long"
        filters["q"] = q
        conditions &= Q(title__icontains=q) | Q(description__icontains=q)

    company = (params.get("company") or "").strip()
    if company:
        if len(company) > _MAX_NAME_FILTER_LENGTH:
            return {}, Q(), "company is too long"
        filters["company"] = company
        conditions &= Q(company__name__icontains=company)

    location = (params.get("location") or "").strip()
    if location:
        if len(location) > _MAX_NAME_FILTER_LENGTH:
            return {}, Q(), "location is too long"
        filters["location"] = location
        conditions &= Q(location__icontains=location)

    remote_type = (params.get("remote_type") or "").strip()
    if remote_type:
        if remote_type not in _REMOTE_TYPES:
            return {}, Q(), "remote_type must be one of: on-site, remote, hybrid"
        filters["remote_type"] = remote_type
        conditions &= Q(remote_type=remote_type)

    role_type = (params.get("role_type") or "").strip()
    if role_type:
        if role_type not in _ROLE_TYPES:
            return {}, Q(), "role_type must be one of: full-time, internship, contract"
        filters["role_type"] = role_type
        conditions &= Q(role_type=role_type)

    skills_raw = (params.get("skills") or "").strip()
    if skills_raw:
        terms = [t.strip() for t in skills_raw.split(",") if t.strip()]
        if len(terms) > _MAX_SKILLS_TERMS or any(
            len(t) > _MAX_SKILL_TERM_LENGTH for t in terms
        ):
            return {}, Q(), "skills parameter is too large"
        dictionary = get_skills_dictionary()
        canonical = sorted(
            {
                resolved[0]
                for term in terms
                if (resolved := dictionary.resolve_alias(term)) is not None
            }
        )
        filters["skills"] = canonical
        if canonical:
            conditions &= Q(
                jobskill__skill__name__in=canonical,
            )
        else:
            # No term resolved to a vocabulary skill: nothing can match.
            conditions &= Q(pk__in=[])

    try:
        min_experience = _decimal_param(
            params.get("min_experience_years"), "min_experience_years"
        )
        if min_experience is not None and min_experience > _MAX_EXPERIENCE_YEARS:
            raise ValueError("min_experience_years is out of range")
    except ValueError as exc:
        return {}, Q(), str(exc)
    if min_experience is not None:
        filters["min_experience_years"] = str(min_experience)
        # Jobs with no stated minimum, or a minimum the candidate meets.
        conditions &= Q(experience_min_years__isnull=True) | Q(
            experience_min_years__lte=min_experience
        )

    try:
        salary_min = _decimal_param(params.get("salary_min"), "salary_min")
        salary_max = _decimal_param(params.get("salary_max"), "salary_max")
    except ValueError as exc:
        return {}, Q(), str(exc)
    if salary_min is not None and salary_max is not None and salary_min > salary_max:
        return {}, Q(), "salary_min must not exceed salary_max"
    if salary_min is not None:
        filters["salary_min"] = str(salary_min)
        # Job's top of range (unknown salary = unbounded) must reach it.
        conditions &= Q(salary_max__isnull=True) | Q(salary_max__gte=salary_min)
    if salary_max is not None:
        filters["salary_max"] = str(salary_max)
        # Job's bottom of range (unknown salary = unbounded) must not exceed it.
        conditions &= Q(salary_min__isnull=True) | Q(salary_min__lte=salary_max)

    return filters, conditions, None


def _job_summary(job: Job) -> dict[str, Any]:
    """Candidate-safe list payload. Internal ingestion/ops fields excluded."""
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company.name,
        "location": job.location,
        "remote_type": job.remote_type,
        "role_type": job.role_type,
        "experience_min_years": (
            float(job.experience_min_years)
            if job.experience_min_years is not None
            else None
        ),
        "experience_max_years": (
            float(job.experience_max_years)
            if job.experience_max_years is not None
            else None
        ),
        "salary_min": (float(job.salary_min) if job.salary_min is not None else None),
        "salary_max": (float(job.salary_max) if job.salary_max is not None else None),
        "salary_currency": job.salary_currency or None,
        "posted_date": job.posted_date.isoformat() if job.posted_date else None,
        "is_sponsored": job.is_sponsored,
        "application_url": job.application_url,
    }


def _job_detail(job: Job) -> dict[str, Any]:
    """Detail payload: summary plus description, requirements, skills."""
    data = _job_summary(job)
    data.update(
        {
            "description": job.description,
            "requirements": job.requirements,
            "skills": [
                {"name": js.skill.name, "is_required": js.is_required}
                for js in job.jobskill_set.all()
            ],
        }
    )
    return data


class _JobPagination(PageNumberPagination):
    """Bounded page-number pagination for job discovery.

    ``page_size`` is client-selectable but clamped; ``page`` must be a
    positive integer. Out-of-range pages return an empty page (DRF
    default), never an error leak.
    """

    page_size = 20
    max_page_size = 50

    def get_page_size(self, request: Any) -> int:
        raw = request.query_params.get("page_size")
        if raw is None:
            return self.page_size
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return self.page_size
        if value < 1:
            return self.page_size
        return min(value, self.max_page_size)

    def get_page_number(self, request: Any, paginator: Any) -> int:
        raw = request.query_params.get("page")
        if raw is None:
            return 1
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return 1
        return value if value >= 1 else 1


class JobListView(APIView):
    """GET /api/jobs/ — paginated discovery of eligible active jobs."""

    permission_classes = [IsAuthenticated]
    pagination_class = _JobPagination

    def get(self, request: Any) -> Response:
        filters, conditions, error = _parse_filters(request)
        if error is not None:
            return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)

        paginator = self.pagination_class()
        page = paginator.get_page_number(request, None)
        page_size = paginator.get_page_size(request)

        cached = cache_service.get_jobs_list(
            page=page,
            page_size=page_size,
            ordering="",
            filters=filters,
        )
        if cached is not None and isinstance(cached, dict):
            count = int(cached.get("count", 0))
            results = cached.get("results", [])
            has_next = page * page_size < count
            return Response(
                {
                    "count": count,
                    "next": (
                        self._page_url(request, page + 1, page_size)
                        if has_next
                        else None
                    ),
                    "previous": (
                        self._page_url(request, page - 1, page_size)
                        if page > 1
                        else None
                    ),
                    "results": results,
                }
            )

        generation = cache_service.jobs_list_generation_snapshot()
        qs = (
            Job.objects.filter(conditions)
            .select_related("company")
            .prefetch_related("jobskill_set__skill")
            .order_by(*_JOB_ORDERING)
            .distinct()
        )
        count = qs.count()
        offset = (page - 1) * page_size
        jobs = list(qs[offset : offset + page_size])
        results = [_job_summary(job) for job in jobs]

        cache_service.set_jobs_list_with_generation(
            page=page,
            page_size=page_size,
            ordering="",
            filters=filters,
            data={"count": count, "results": results},
            generation=generation,
        )

        has_next = offset + page_size < count
        has_prev = page > 1
        return Response(
            {
                "count": count,
                "next": (
                    self._page_url(request, page + 1, page_size) if has_next else None
                ),
                "previous": (
                    self._page_url(request, page - 1, page_size) if has_prev else None
                ),
                "results": results,
            }
        )

    @staticmethod
    def _page_url(request: Any, page: int, page_size: int) -> str:
        """Build a next/previous URL preserving the original query params."""
        query = request.query_params.copy()
        query["page"] = str(page)
        query["page_size"] = str(page_size)
        return f"{request.path}?{query.urlencode()}"


class JobDetailView(APIView):
    """GET /api/jobs/<id>/ — detail for one eligible active job."""

    permission_classes = [IsAuthenticated]

    def get(self, request: Any, job_id: int) -> Response:
        job = (
            Job.objects.filter(pk=job_id, is_active=True)
            .select_related("company")
            .prefetch_related("jobskill_set__skill")
            .first()
        )
        if job is None:
            raise Http404
        return Response(_job_detail(job))


class JobApplyView(APIView):
    """POST /api/jobs/<id>/apply/ — record a click and return apply URL.

    SPEC Application Flow: MatchHire records the click and redirects to
    the official company application URL ingested from the source. Only
    active jobs are appliable; inactive/missing jobs are 404s. The
    endpoint never mutates the Job row.
    """

    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "job_apply"

    def post(self, request: Any, job_id: int) -> Response:
        job = Job.objects.filter(pk=job_id, is_active=True).first()
        if job is None:
            raise Http404

        profile = get_or_create_profile(request.user)
        ApplicationClick.objects.create(
            candidate=profile,
            job=job,
            ip_address=_client_ip(request),
            user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:500],
        )
        return Response({"application_url": job.application_url})


def _client_ip(request: Any) -> str | None:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


__all__ = [
    "JobApplyView",
    "JobDetailView",
    "JobListView",
]
