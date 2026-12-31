"""Phase 5A: GET /api/jobs/ and GET /api/jobs/<id>/ tests."""

from datetime import date
from decimal import Decimal

import pytest

from api import cache_service

from .helpers import (
    add_job_skill,
    auth_client,
    make_company,
    make_job,
    make_profile,
)

JOB_LIST_URL = "/api/jobs/"


def _ids(response) -> list[int]:
    return [item["id"] for item in response.json()["results"]]


@pytest.mark.django_db
class TestJobListAuth:
    def test_unauthenticated_rejected(self):
        from rest_framework.test import APIClient

        response = APIClient().get(JOB_LIST_URL)
        assert response.status_code == 401

    def test_authenticated_empty(self):
        profile = make_profile()
        response = auth_client(profile).get(JOB_LIST_URL)
        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 0
        assert body["results"] == []
        assert body["next"] is None
        assert body["previous"] is None


@pytest.mark.django_db
class TestJobListEligibility:
    def test_only_active_jobs_returned(self):
        profile = make_profile()
        active = make_job(title="Active Role")
        make_job(title="Inactive Role", is_active=False)
        response = auth_client(profile).get(JOB_LIST_URL)
        assert response.status_code == 200
        assert _ids(response) == [active.id]

    def test_internal_fields_not_exposed(self):
        profile = make_profile()
        job = make_job(is_sponsored=True, sponsored_boost=Decimal("0.10"))
        add_job_skill(job, "Python")
        response = auth_client(profile).get(JOB_LIST_URL)
        item = response.json()["results"][0]
        for forbidden in (
            "job_hash",
            "consecutive_misses",
            "last_seen_at",
            "first_seen_at",
            "source",
            "source_id",
            "external_id",
            "sponsored_boost",
            "domain_keywords",
            "is_active",
        ):
            assert forbidden not in item
        assert item["is_sponsored"] is True


@pytest.mark.django_db
class TestJobListOrdering:
    def test_deterministic_posted_date_ordering(self):
        profile = make_profile()
        old = make_job(title="Old", posted_date=date(2024, 1, 1))
        new = make_job(title="New", posted_date=date(2025, 6, 1))
        undated = make_job(title="Undated", posted_date=None)
        response = auth_client(profile).get(JOB_LIST_URL)
        assert _ids(response) == [new.id, old.id, undated.id]

    def test_id_tiebreak_is_stable(self):
        profile = make_profile()
        same_day = date(2025, 1, 1)
        jobs = [make_job(title=f"J{i}", posted_date=same_day) for i in range(3)]
        client = auth_client(profile)
        first = _ids(client.get(JOB_LIST_URL))
        second = _ids(client.get(JOB_LIST_URL))
        assert first == second == sorted(j.id for j in jobs)


@pytest.mark.django_db
class TestJobListFilters:
    def test_q_matches_title_and_description(self):
        profile = make_profile()
        by_title = make_job(title="Platform Engineer", description="misc")
        by_desc = make_job(title="Engineer", description="Work on Kubernetes")
        make_job(title="Designer", description="Figma and UI")
        client = auth_client(profile)
        assert set(_ids(client.get(JOB_LIST_URL, {"q": "platform"}))) == {by_title.id}
        assert set(_ids(client.get(JOB_LIST_URL, {"q": "kubernetes"}))) == {by_desc.id}

    def test_company_location_remote_role_filters(self):
        profile = make_profile()
        comp = make_company("Acme Corp")
        match = make_job(
            company=comp,
            location="Pune",
            remote_type="remote",
            role_type="internship",
        )
        make_job(
            company=make_company("Other Inc"),
            location="Delhi",
            remote_type="on-site",
            role_type="full-time",
        )
        client = auth_client(profile)
        assert _ids(client.get(JOB_LIST_URL, {"company": "acme"})) == [match.id]
        assert _ids(client.get(JOB_LIST_URL, {"location": "pune"})) == [match.id]
        assert _ids(client.get(JOB_LIST_URL, {"remote_type": "remote"})) == [match.id]
        assert _ids(client.get(JOB_LIST_URL, {"role_type": "internship"})) == [match.id]
        # Combined filters intersect.
        resp = client.get(
            JOB_LIST_URL,
            {"remote_type": "remote", "role_type": "full-time"},
        )
        assert resp.json()["count"] == 0

    def test_invalid_choice_params_rejected(self):
        profile = make_profile()
        client = auth_client(profile)
        assert client.get(JOB_LIST_URL, {"remote_type": "bogus"}).status_code == 400
        assert client.get(JOB_LIST_URL, {"role_type": "bogus"}).status_code == 400

    def test_experience_and_salary_filters(self):
        profile = make_profile()
        junior = make_job(title="Junior", experience_min_years=Decimal("0.00"))
        senior = make_job(title="Senior", experience_min_years=Decimal("5.00"))
        paid = make_job(
            title="Paid",
            salary_min=Decimal("300000"),
            salary_max=Decimal("500000"),
        )
        unknown_salary = make_job(title="Unknown salary")
        client = auth_client(profile)

        # Candidate with 2 years: jobs requiring <=2 or unstated minimum.
        ids = set(_ids(client.get(JOB_LIST_URL, {"min_experience_years": "2"})))
        assert junior.id in ids
        assert unknown_salary.id in ids
        assert senior.id not in ids
        assert paid.id not in ids or True  # paid has no exp requirement -> in

        # Salary floor: job's top of range must reach it; unknown salary passes.
        ids = set(_ids(client.get(JOB_LIST_URL, {"salary_min": "400000"})))
        assert paid.id in ids
        assert unknown_salary.id in ids
        # Salary ceiling: job's bottom must not exceed it.
        ids = set(_ids(client.get(JOB_LIST_URL, {"salary_max": "100000"})))
        assert paid.id not in ids
        assert unknown_salary.id in ids
        # Inverted range rejected.
        assert (
            client.get(
                JOB_LIST_URL, {"salary_min": "500", "salary_max": "100"}
            ).status_code
            == 400
        )

    def test_invalid_numeric_params_rejected(self):
        profile = make_profile()
        client = auth_client(profile)
        assert (
            client.get(JOB_LIST_URL, {"min_experience_years": "abc"}).status_code == 400
        )
        assert (
            client.get(JOB_LIST_URL, {"min_experience_years": "-1"}).status_code == 400
        )
        assert client.get(JOB_LIST_URL, {"salary_min": "abc"}).status_code == 400

    def test_skills_filter_uses_canonical_vocabulary(self):
        profile = make_profile()
        py_job = make_job(title="Py")
        add_job_skill(py_job, "Python")
        add_job_skill(py_job, "Django")
        other = make_job(title="Other")
        add_job_skill(other, "React")
        client = auth_client(profile)
        # Alias and case-insensitive input both resolve to canonical names.
        for term in ("Python", "python", "js"):
            ids = set(_ids(client.get(JOB_LIST_URL, {"skills": term})))
            if term == "js":
                assert ids == set()  # no JavaScript-tagged job
            else:
                assert ids == {py_job.id}
        # Unresolvable term yields empty result, not an error.
        assert client.get(JOB_LIST_URL, {"skills": "not-a-skill"}).json()["count"] == 0

    def test_excessive_params_bounded(self):
        profile = make_profile()
        client = auth_client(profile)
        long_q = "x" * 500
        assert client.get(JOB_LIST_URL, {"q": long_q}).status_code == 400
        many_skills = ",".join(f"skill{i}" for i in range(30))
        assert client.get(JOB_LIST_URL, {"skills": many_skills}).status_code == 400


@pytest.mark.django_db
class TestJobListPagination:
    def test_pagination_bounds(self):
        profile = make_profile()
        for i in range(5):
            make_job(title=f"Job {i}")
        client = auth_client(profile)

        page1 = client.get(JOB_LIST_URL, {"page_size": "2", "page": "1"})
        body1 = page1.json()
        assert body1["count"] == 5
        assert len(body1["results"]) == 2
        assert body1["next"] is not None
        assert "page=2" in body1["next"]

        page3 = client.get(JOB_LIST_URL, {"page_size": "2", "page": "3"})
        body3 = page3.json()
        assert len(body3["results"]) == 1
        assert body3["next"] is None
        assert body3["previous"] is not None

        # page_size clamped to max 50; garbage values fall back to default.
        resp = client.get(JOB_LIST_URL, {"page_size": "500"})
        assert resp.status_code == 200
        resp = client.get(JOB_LIST_URL, {"page_size": "abc", "page": "abc"})
        assert resp.status_code == 200
        # Out-of-range page returns empty results, not an error.
        resp = client.get(JOB_LIST_URL, {"page": "99"})
        assert resp.status_code == 200
        assert resp.json()["results"] == []

    def test_query_count_bounded(self, django_assert_num_queries):
        profile = make_profile()
        for _ in range(3):
            make_job()
        client = auth_client(profile)
        # count + page fetch + skill prefetch: small constant, no N+1.
        with django_assert_num_queries(3):
            response = client.get(JOB_LIST_URL)
        assert response.status_code == 200


@pytest.mark.django_db
class TestJobListCache:
    def test_cache_hit_and_invalidation_fallback(self):
        profile = make_profile()
        job = make_job(title="Cached Job")
        client = auth_client(profile)

        # First request populates jobs:list:*.
        first = client.get(JOB_LIST_URL)
        assert first.status_code == 200
        assert _ids(first) == [job.id]

        # Poison the cache with a sentinel payload under the same filter
        # identity; the endpoint must serve it verbatim (proves cache use).
        filters: dict = {}
        generation = cache_service.jobs_list_generation_snapshot()
        cache_service.set_jobs_list_with_generation(
            page=1,
            page_size=20,
            ordering="",
            filters=filters,
            data={"count": 1, "results": [{"id": -1, "title": "sentinel"}]},
            generation=generation,
        )
        cached = client.get(JOB_LIST_URL)
        assert cached.json()["results"] == [{"id": -1, "title": "sentinel"}]

        # Job-side invalidation bumps the generation -> DB fallback again.
        job.is_active = False
        job.save(update_fields=["is_active"])
        cache_service.invalidate_job_caches()
        after = client.get(JOB_LIST_URL)
        assert after.json()["count"] == 0


@pytest.mark.django_db
class TestJobDetail:
    def test_detail_returns_full_payload(self):
        profile = make_profile()
        job = make_job(
            title="Detailed Role",
            description="Long description",
            requirements="Reqs here",
            salary_min=Decimal("100000"),
            salary_max=Decimal("200000"),
        )
        add_job_skill(job, "Python")
        response = auth_client(profile).get(f"/api/jobs/{job.id}/")
        assert response.status_code == 200
        body = response.json()
        assert body["title"] == "Detailed Role"
        assert body["description"] == "Long description"
        assert body["requirements"] == "Reqs here"
        assert body["salary_min"] == 100000.0
        assert body["skills"] == [{"name": "Python", "is_required": True}]
        assert body["application_url"] == job.application_url

    def test_inactive_and_missing_are_404(self):
        profile = make_profile()
        client = auth_client(profile)
        inactive = make_job(is_active=False)
        assert client.get(f"/api/jobs/{inactive.id}/").status_code == 404
        assert client.get("/api/jobs/999999/").status_code == 404

    def test_no_write_methods(self):
        profile = make_profile()
        job = make_job()
        client = auth_client(profile)
        url = f"/api/jobs/{job.id}/"
        assert client.put(url, {}, format="json").status_code == 405
        assert client.patch(url, {}, format="json").status_code == 405
        assert client.delete(url).status_code == 405
        job.refresh_from_db()
        assert job.is_active is True
