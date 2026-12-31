"""Candidate-facing match feed and match-explanation endpoints (Phase 5A).

Contract (see docs/CANDIDATE_API.md):

- ``GET /api/me/matches/``          ranked match feed for the caller
- ``GET /api/me/matches/<job_id>/`` match explanation + job info for one job

Identity is always ``request.user`` -> ``CandidateProfile``; no
candidate id is ever accepted from the client. Scores are NEVER
recomputed in the request path: the feed reads persisted ``MatchScore``
rows through the Gate-5 cache (``match:{uid}:top50``) with the
``top_match_scores`` DB fallback, preserving the Gate-7 sponsored
placement cap. A candidate whose durable matching work is still dirty
gets ``status="pending"`` — the API never runs matching synchronously.
"""

import logging
from decimal import Decimal
from typing import Any

from django.http import Http404
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from api import cache_service, matching_service, sponsorship
from api.candidate import get_or_create_profile
from api.jobs.views import _job_detail, _job_summary
from api.models import CandidateMatchWork, CandidateProfile, Job, MatchScore

logger = logging.getLogger(__name__)

# Component weights from the SPEC match-score formula. Exposed verbatim
# so clients can present an honest breakdown; never recomputed here.
_COMPONENT_WEIGHTS = {
    "skill_similarity": Decimal("0.50"),
    "experience_match": Decimal("0.30"),
    "keyword_overlap": Decimal("0.20"),
}

_COMPONENT_LABELS = {
    "skill_similarity": "Skill similarity",
    "experience_match": "Experience match",
    "keyword_overlap": "Domain keyword overlap",
}


class _MatchPagination(PageNumberPagination):
    """Bounded pagination over the ranked top-50 feed."""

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
        return min(value, self.max_page_size) if value >= 1 else self.page_size

    def get_page_number(self, request: Any, paginator: Any) -> int:
        raw = request.query_params.get("page")
        if raw is None:
            return 1
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return 1
        return value if value >= 1 else 1


def _match_status(profile_id: int) -> str:
    """``"pending"`` while durable matching work is outstanding, else ``"ready"``.

    Reads ``CandidateMatchWork`` only — never triggers scoring. A
    missing work row means nothing is pending.
    """
    work = (
        CandidateMatchWork.objects.filter(candidate_id=profile_id)
        .values_list("generation", "acked_generation")
        .first()
    )
    if work is not None and work[0] > work[1]:
        return "pending"
    return "ready"


def _feed_entries(profile: CandidateProfile) -> list[dict[str, Any]]:
    """Ranked feed entries: ``{job_id, base_score, is_sponsored}``.

    Cache first (``match:{uid}:top50`` — already cap-ordered); DB
    fallback recomputes the same ordering via ``top_match_scores``.
    Both paths preserve the Gate-7 sponsored cap and (-final_score,
    job_id) tie-break; ``base_score`` is the organic score.
    """
    cached = cache_service.get_top50_matches(profile.id)
    if cached is not None:
        entries = []
        for item in cached:
            if not isinstance(item, dict):
                continue
            try:
                entries.append(
                    {
                        "job_id": int(item["job_id"]),
                        "base_score": Decimal(str(item["base_score"])),
                        "is_sponsored": bool(item.get("is_sponsored")),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        return entries

    scores = matching_service.top_match_scores(
        profile, limit=cache_service.TOP_MATCHES_LIMIT
    )
    return [
        {
            "job_id": ms.job_id,
            "base_score": ms.base_score,
            "is_sponsored": ms.job.is_sponsored,
        }
        for ms in scores
    ]


def _feed_item(job: Job, entry: dict[str, Any]) -> dict[str, Any]:
    base = entry["base_score"]
    data = _job_summary(job)
    data["match_percentage"] = round(float(base) * 100, 1)
    return data


class MatchFeedView(APIView):
    """GET /api/me/matches/ — the caller's ranked match feed."""

    permission_classes = [IsAuthenticated]

    def get(self, request: Any) -> Response:
        profile = get_or_create_profile(request.user)

        entries = _feed_entries(profile)
        job_ids = [e["job_id"] for e in entries]
        jobs = {
            job.id: job
            for job in Job.objects.filter(
                id__in=job_ids, is_active=True
            ).select_related("company")
        }
        # Inactive jobs never surface, even if a stale cache payload or
        # not-yet-deleted MatchScore row still references them.
        items = [
            _feed_item(jobs[e["job_id"]], e) for e in entries if e["job_id"] in jobs
        ]

        paginator = _MatchPagination()
        page = paginator.get_page_number(request, None)
        page_size = paginator.get_page_size(request)
        count = len(items)
        offset = (page - 1) * page_size
        page_items = items[offset : offset + page_size]

        feed_status = _match_status(profile.id)
        return Response(
            {
                "status": feed_status,
                "count": count,
                "next": (
                    self._page_url(request, page + 1, page_size)
                    if offset + page_size < count
                    else None
                ),
                "previous": (
                    self._page_url(request, page - 1, page_size) if page > 1 else None
                ),
                "results": page_items,
            }
        )

    @staticmethod
    def _page_url(request: Any, page: int, page_size: int) -> str:
        query = request.query_params.copy()
        query["page"] = str(page)
        query["page_size"] = str(page_size)
        return f"{request.path}?{query.urlencode()}"


def _component_value(raw: Decimal | None) -> dict[str, Any]:
    """Honest component entry: value plus availability, never inferred."""
    if raw is None:
        return {"value": None, "available": False}
    return {"value": float(raw), "available": True}


def _explanation(match: MatchScore, job: Job) -> dict[str, Any]:
    """Structured, honest explanation of one persisted match.

    Component scores are the stored values verbatim — the API never
    claims a candidate possesses a skill, never infers proficiency, and
    keeps the organic ``base_score`` separate from sponsorship. A
    ``None`` component is reported as unavailable rather than guessed.
    """
    components = []
    for key, weight in _COMPONENT_WEIGHTS.items():
        entry = _component_value(getattr(match, key))
        components.append(
            {
                "key": key,
                "label": _COMPONENT_LABELS[key],
                "weight": float(weight),
                "value": entry["value"],
                "available": entry["available"],
            }
        )

    boost = sponsorship.effective_boost(
        job.is_sponsored, job.sponsored_boost, match.base_score
    )
    return {
        "formula": (
            "match_score = 0.50 * skill_similarity "
            "+ 0.30 * experience_match + 0.20 * keyword_overlap"
        ),
        "organic_score": float(match.base_score),
        "match_percentage": round(float(match.base_score) * 100, 1),
        "components": components,
        "sponsorship": {
            "is_sponsored": job.is_sponsored,
            "boost": (
                str(job.sponsored_boost) if job.sponsored_boost is not None else None
            ),
            "boost_applied": boost > 0,
        },
        "computed_at": (match.computed_at.isoformat() if match.computed_at else None),
    }


class MatchDetailView(APIView):
    """GET /api/me/matches/<job_id>/ — explanation for one of the caller's matches."""

    permission_classes = [IsAuthenticated]

    def get(self, request: Any, job_id: int) -> Response:
        profile = get_or_create_profile(request.user)
        match = (
            MatchScore.objects.filter(
                candidate=profile, job_id=job_id, job__is_active=True
            )
            .select_related("job__company")
            .prefetch_related("job__jobskill_set__skill")
            .first()
        )
        if match is None:
            # Same 404 for "no match", "inactive job", and "not yours" —
            # match existence is never leaked across candidates.
            raise Http404

        job = match.job
        data = _job_detail(job)
        data["match"] = _explanation(match, job)
        return Response(data)
