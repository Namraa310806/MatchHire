"""Phase 5A: GET /api/me/matches/ and /api/me/matches/<job_id>/ tests."""

from decimal import Decimal
from unittest.mock import patch

import pytest

from api import cache_service
from api.models import CandidateMatchWork, User

from .helpers import (
    auth_client,
    make_job,
    make_match,
    make_profile,
)

FEED_URL = "/api/me/matches/"


def _detail_url(job_id: int) -> str:
    return f"/api/me/matches/{job_id}/"


@pytest.mark.django_db
class TestMatchFeedAuth:
    def test_unauthenticated_rejected(self):
        from rest_framework.test import APIClient

        assert APIClient().get(FEED_URL).status_code == 401

    def test_detail_unauthenticated_rejected(self):
        from rest_framework.test import APIClient

        assert APIClient().get(_detail_url(1)).status_code == 401


@pytest.mark.django_db
class TestMatchFeedEmpty:
    def test_no_scores_ready_empty(self):
        profile = make_profile()
        # Simulate completed drain: work row acked, zero scores.
        CandidateMatchWork.objects.create(
            candidate=profile, generation=1, acked_generation=1
        )
        response = auth_client(profile).get(FEED_URL)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ready"
        assert body["results"] == []
        assert body["count"] == 0

    def test_pending_when_work_dirty(self):
        profile = make_profile()
        CandidateMatchWork.objects.create(
            candidate=profile, generation=2, acked_generation=1
        )
        response = auth_client(profile).get(FEED_URL)
        body = response.json()
        assert body["status"] == "pending"
        assert body["results"] == []

    def test_lazy_profile_gets_pending_status(self):
        # User without a CandidateProfile row: the view creates one and
        # the Phase 4.2 hook marks it dirty -> pending; the request path
        # never runs matching synchronously.
        from rest_framework.test import APIClient

        user = User.objects.create_user(email="bare@example.com", password="x")
        client = APIClient()
        client.force_authenticate(user=user)
        response = client.get(FEED_URL)
        assert response.status_code == 200
        assert response.json()["status"] == "pending"


@pytest.mark.django_db
class TestMatchFeedRanking:
    def test_own_matches_ordered_by_final_score(self):
        profile = make_profile()
        low = make_job(title="Low")
        high = make_job(title="High")
        make_match(profile, low, base="0.3000", final="0.3000")
        make_match(profile, high, base="0.9000", final="0.9000")
        response = auth_client(profile).get(FEED_URL)
        body = response.json()
        assert [r["id"] for r in body["results"]] == [high.id, low.id]
        assert body["results"][0]["match_percentage"] == 90.0

    def test_candidate_isolation(self):
        profile = make_profile()
        other = make_profile()
        mine = make_job(title="Mine")
        theirs = make_job(title="Theirs")
        make_match(profile, mine, base="0.8000")
        make_match(other, theirs, base="0.9000")
        response = auth_client(profile).get(FEED_URL)
        ids = [r["id"] for r in response.json()["results"]]
        assert ids == [mine.id]

    def test_inactive_job_excluded(self):
        profile = make_profile()
        job = make_job(title="Was active")
        make_match(profile, job, base="0.9000")
        job.is_active = False
        job.save(update_fields=["is_active"])
        response = auth_client(profile).get(FEED_URL)
        assert response.json()["results"] == []

    def test_sponsored_cap_respected(self):
        profile = make_profile()
        # Three sponsored jobs boosted to final_score 1.0 would occupy
        # the top of the feed; the Gate-7 cap allows at most 2 sponsored
        # entries inside the first 10 positions — the third is deferred.
        sponsored = []
        for i in range(3):
            job = make_job(
                title=f"Sponsored {i}",
                is_sponsored=True,
                sponsored_boost=Decimal("0.1500"),
            )
            sponsored.append(job)
            make_match(profile, job, base="0.8500", final="1.0000")
        # Ten organic jobs below the sponsored finals fill the window.
        for i in range(10):
            job = make_job(title=f"Organic {i}")
            make_match(
                profile,
                job,
                base=f"0.{80 - i}00",
                final=f"0.{80 - i}00",
            )
        response = auth_client(profile).get(FEED_URL)
        results = response.json()["results"]
        assert len(results) == 13
        first_ten = results[:10]
        sponsored_in_first_ten = [r for r in first_ten if r["is_sponsored"]]
        assert len(sponsored_in_first_ten) == 2
        # The deferred sponsored job lands at position 11 (index 10).
        assert results[10]["is_sponsored"] is True
        assert results[10]["id"] == sponsored[2].id

    def test_pagination_over_feed(self):
        profile = make_profile()
        for i in range(3):
            job = make_job(title=f"J{i}")
            make_match(profile, job, base=f"0.{900 - i}00")
        client = auth_client(profile)
        page1 = client.get(FEED_URL, {"page_size": "2", "page": "1"}).json()
        page2 = client.get(FEED_URL, {"page_size": "2", "page": "2"}).json()
        assert page1["count"] == 3
        assert len(page1["results"]) == 2
        assert len(page2["results"]) == 1
        assert page1["next"] is not None
        all_ids = [r["id"] for r in page1["results"] + page2["results"]]
        assert len(set(all_ids)) == 3


@pytest.mark.django_db
class TestMatchFeedCache:
    def test_cache_hit_path_used(self):
        profile = make_profile()
        job = make_job(title="Cached")
        make_match(profile, job, base="0.7000")
        client = auth_client(profile)

        sentinel_entries = [
            {"job_id": job.id, "base_score": "0.1234", "is_sponsored": False}
        ]
        with patch.object(
            cache_service, "get_top50_matches", return_value=sentinel_entries
        ) as mocked:
            response = client.get(FEED_URL)
        assert mocked.called
        body = response.json()
        assert body["results"][0]["match_percentage"] == 12.3

    def test_db_fallback_when_cache_empty(self):
        profile = make_profile()
        job = make_job(title="Fallback")
        make_match(profile, job, base="0.6000")
        # locmem cache is empty in tests -> DB fallback path.
        response = auth_client(profile).get(FEED_URL)
        assert response.json()["results"][0]["id"] == job.id

    def test_inactive_job_dropped_despite_cache(self):
        profile = make_profile()
        job = make_job(title="Stale cache entry")
        make_match(profile, job, base="0.8000")
        job.is_active = False
        job.save(update_fields=["is_active"])
        # Even if a stale cache payload references the job, the feed
        # re-filters on is_active at read time.
        entries = [{"job_id": job.id, "base_score": "0.8000", "is_sponsored": False}]
        with patch.object(cache_service, "get_top50_matches", return_value=entries):
            response = auth_client(profile).get(FEED_URL)
        assert response.json()["results"] == []


@pytest.mark.django_db
class TestMatchDetail:
    def test_detail_returns_components_and_job(self):
        profile = make_profile()
        job = make_job(title="Explained")
        make_match(
            profile,
            job,
            base="0.8200",
            skill="0.9000",
            experience="0.7000",
            keyword="0.6000",
        )
        response = auth_client(profile).get(_detail_url(job.id))
        assert response.status_code == 200
        body = response.json()
        assert body["title"] == "Explained"
        match = body["match"]
        assert match["organic_score"] == 0.82
        assert match["match_percentage"] == 82.0
        comps = {c["key"]: c for c in match["components"]}
        assert comps["skill_similarity"]["value"] == 0.9
        assert comps["skill_similarity"]["weight"] == 0.5
        assert comps["experience_match"]["value"] == 0.7
        assert comps["keyword_overlap"]["value"] == 0.6
        assert match["sponsorship"]["is_sponsored"] is False
        assert match["sponsorship"]["boost_applied"] is False

    def test_missing_components_reported_unavailable(self):
        profile = make_profile()
        job = make_job(title="Partial")
        make_match(profile, job, base="0.5000", skill=None, experience=None)
        response = auth_client(profile).get(_detail_url(job.id))
        comps = {c["key"]: c for c in response.json()["match"]["components"]}
        assert comps["skill_similarity"]["available"] is False
        assert comps["skill_similarity"]["value"] is None
        assert comps["keyword_overlap"]["available"] is True

    def test_sponsored_boost_exposed_separately(self):
        profile = make_profile()
        job = make_job(
            title="Sponsored",
            is_sponsored=True,
            sponsored_boost=Decimal("0.1000"),
        )
        # base 0.50 >= 0.40 threshold -> boost applies to final only.
        make_match(profile, job, base="0.5000", final="0.6000")
        body = auth_client(profile).get(_detail_url(job.id)).json()
        match = body["match"]
        assert match["organic_score"] == 0.5
        assert match["sponsorship"]["is_sponsored"] is True
        assert match["sponsorship"]["boost"] == "0.10"
        assert match["sponsorship"]["boost_applied"] is True
        # Organic score never includes the boost.
        assert match["organic_score"] != 0.6

    def test_cross_candidate_and_inactive_are_404(self):
        profile = make_profile()
        other = make_profile()
        job = make_job(title="Theirs")
        make_match(other, job, base="0.9000")
        client = auth_client(profile)
        assert client.get(_detail_url(job.id)).status_code == 404

        own_job = make_job(title="Mine then inactive")
        make_match(profile, own_job, base="0.8000")
        own_job.is_active = False
        own_job.save(update_fields=["is_active"])
        assert client.get(_detail_url(own_job.id)).status_code == 404
        assert client.get(_detail_url(999999)).status_code == 404

    def test_no_private_candidate_data_leaked(self):
        profile = make_profile()
        job = make_job(title="Clean")
        make_match(profile, job)
        body = auth_client(profile).get(_detail_url(job.id)).json()
        flat = str(body)
        for forbidden in (
            "resume_file",
            "extracted_domain_keywords",
            "candidate_id",
            "total_experience_years",
            "proficiency",
            "evidence",
        ):
            assert forbidden not in flat
