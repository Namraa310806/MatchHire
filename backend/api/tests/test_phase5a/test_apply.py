"""Phase 5A: POST /api/jobs/<id>/apply/ tests."""

import pytest

from api.models import ApplicationClick, Job

from .helpers import auth_client, make_job, make_profile


def _apply_url(job_id: int) -> str:
    return f"/api/jobs/{job_id}/apply/"


@pytest.mark.django_db
class TestApplyEndpoint:
    def test_apply_records_click_and_returns_url(self):
        profile = make_profile()
        job = make_job(title="Apply Me")
        client = auth_client(profile)
        response = client.post(_apply_url(job.id), {}, format="json")
        assert response.status_code == 200
        assert response.json() == {"application_url": job.application_url}

        click = ApplicationClick.objects.get(candidate=profile, job=job)
        assert click.candidate_id == profile.id
        assert click.job_id == job.id

    def test_apply_does_not_mutate_job(self):
        profile = make_profile()
        job = make_job(is_active=True, is_sponsored=False)
        before = Job.objects.values().get(pk=job.id)
        auth_client(profile).post(_apply_url(job.id), {}, format="json")
        after = Job.objects.values().get(pk=job.id)
        assert before == after

    def test_inactive_and_missing_jobs_404_no_click(self):
        profile = make_profile()
        client = auth_client(profile)
        inactive = make_job(is_active=False)
        assert (
            client.post(_apply_url(inactive.id), {}, format="json").status_code == 404
        )
        assert client.post(_apply_url(999999), {}, format="json").status_code == 404
        assert ApplicationClick.objects.count() == 0

    def test_unauthenticated_rejected(self):
        from rest_framework.test import APIClient

        job = make_job()
        assert (
            APIClient().post(_apply_url(job.id), {}, format="json").status_code == 401
        )

    def test_get_not_allowed(self):
        profile = make_profile()
        job = make_job()
        assert auth_client(profile).get(_apply_url(job.id)).status_code == 405

    def test_repeated_clicks_allowed_and_attributed(self):
        profile = make_profile()
        other = make_profile()
        job = make_job()
        client = auth_client(profile)
        assert client.post(_apply_url(job.id), {}, format="json").status_code == 200
        assert client.post(_apply_url(job.id), {}, format="json").status_code == 200
        assert ApplicationClick.objects.filter(job=job).count() == 2
        assert ApplicationClick.objects.filter(job=job, candidate=other).count() == 0
