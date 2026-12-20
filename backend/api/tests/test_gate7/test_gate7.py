"""Gate 7 tests: sponsored boost, eligibility, cap, and admin surface."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib import admin as django_admin
from django.test import SimpleTestCase, TestCase

from api import cache_service
from api.admin import JobAdmin
from api.ingestion.persistence import bulk_upsert_jobs
from api.matching_service import compute_and_persist_matches, top_match_scores
from api.models import Job, MatchScore
from api.sponsorship import (
    SPONSORED_MAX_BOOST,
    SPONSORED_MIN_BASE_SCORE,
    SPONSORED_RANK_CAP,
    RankEntry,
    effective_boost,
    final_score,
    rank_with_sponsored_cap,
)
from api.tests.test_gate4.test_gate4 import Gate4Base, make_record

D = Decimal


def _job(external_id, url, **over):
    base = {
        "external_id": external_id,
        "application_url": url,
        # Two matched + two unmatched skills keep base_score < 1.0 so a
        # boost visibly raises final_score.
        "skills": ["Python", "Django", "React", "Kubernetes"],
        "description": "Fintech backend role.",
    }
    base.update(over)
    return base


class SponsorshipRuleTests(SimpleTestCase):
    """Pure-function coverage of the approved Gate-7 rules."""

    def test_boost_requires_sponsored_flag(self):
        self.assertEqual(effective_boost(False, D("0.10"), D("0.80")), D("0.0000"))

    def test_boost_requires_base_at_threshold(self):
        at = SPONSORED_MIN_BASE_SCORE
        below = at - D("0.0001")
        self.assertEqual(effective_boost(True, D("0.10"), at), D("0.1000"))
        self.assertEqual(effective_boost(True, D("0.10"), below), D("0.0000"))

    def test_missing_and_invalid_boost_fails_safe(self):
        for bad in (None, D("-0.01"), D("0.16"), D("99.99"), "not-a-number"):
            self.assertEqual(
                effective_boost(True, bad, D("0.80")), D("0.0000"), msg=repr(bad)
            )

    def test_boost_range_bounds(self):
        self.assertEqual(effective_boost(True, D("0.00"), D("0.80")), D("0.0000"))
        self.assertEqual(
            effective_boost(True, SPONSORED_MAX_BOOST, D("0.80")),
            SPONSORED_MAX_BOOST,
        )

    def test_final_score_capped_at_one(self):
        self.assertEqual(final_score(D("0.95"), True, D("0.15")), D("1.0000"))
        self.assertEqual(final_score(D("0.50"), True, D("0.10")), D("0.6000"))
        self.assertEqual(final_score(D("0.50"), False, D("0.10")), D("0.5000"))


def _entries(specs):
    """specs: list of (job_id, final_score_str, is_sponsored)."""
    return [
        RankEntry(job_id=jid, final_score=D(score), is_sponsored=sp, item=jid)
        for jid, score, sp in specs
    ]


class SponsoredCapTests(SimpleTestCase):
    """Placement cap: max 2 sponsored inside the first 10 positions."""

    def test_cap_demotes_excess_sponsored(self):
        # 4 sponsored + 10 organic, sponsored rank first by score.
        specs = [(i, "0.9000", True) for i in range(1, 5)] + [
            (i, "0.8000", False) for i in range(5, 15)
        ]
        ranked = rank_with_sponsored_cap(_entries(specs))
        job_ids = [e.item for e in ranked]
        self.assertEqual(
            job_ids,
            [1, 2, 5, 6, 7, 8, 9, 10, 11, 12, 3, 4, 13, 14],
        )
        self.assertEqual(sum(1 for jid in job_ids[:10] if jid <= 4), 2)

    def test_under_cap_unchanged(self):
        specs = [(1, "0.9", True), (2, "0.8", True)] + [
            (i, "0.7", False) for i in range(3, 13)
        ]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], list(range(1, 13)))

    def test_ties_break_by_job_id_regardless_of_sponsorship(self):
        specs = [(5, "0.9000", True), (2, "0.9000", False), (9, "0.9000", True)]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], [2, 5, 9])

    def test_no_sponsored_is_score_order(self):
        specs = [(3, "0.5", False), (1, "0.9", False), (2, "0.9", False)]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], [1, 2, 3])

    def test_tiny_all_sponsored_feed_excludes_excess(self):
        # Strict cap: 5 sponsored, identical scores. Only the first CAP
        # sponsored may appear; the rest cannot be demoted beyond
        # position 10 (feed < window) so they are excluded entirely.
        specs = [(i, "0.9000", True) for i in range(1, 6)]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], [1, 2])

    def test_small_mixed_feed_excludes_undemotable_sponsored(self):
        # 3 sponsored + 2 organic, all inside the window. The third
        # sponsored cannot reach position 11 -> excluded.
        specs = [
            (1, "0.90", True),
            (2, "0.85", True),
            (3, "0.80", True),
            (4, "0.70", False),
            (5, "0.60", False),
        ]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], [1, 2, 4, 5])

    def test_all_sponsored_large_feed_keeps_only_cap(self):
        # 12 sponsored, no organic filler: window can hold at most CAP
        # sponsored and there is nothing else to fill it, so only the
        # top CAP sponsored are returned.
        specs = [(i, "0.9000", True) for i in range(1, 13)]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], [1, 2])

    def test_exact_cap_boundary_no_exclusion(self):
        # Exactly CAP sponsored inside the window: nothing deferred.
        specs = [(1, "0.9", True), (2, "0.85", True)] + [
            (i, "0.5", False) for i in range(3, 13)
        ]
        ranked = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual([e.item for e in ranked], list(range(1, 13)))

    def test_cap_boundary_plus_one_defers(self):
        # CAP+1 sponsored with enough organic filler: the third is
        # demoted to position 11, not excluded.
        specs = [(i, "0.9", True) for i in range(1, 4)] + [
            (i, "0.5", False) for i in range(4, 14)
        ]
        ranked = rank_with_sponsored_cap(_entries(specs))
        job_ids = [e.item for e in ranked]
        self.assertEqual(job_ids[:10], [1, 2, 4, 5, 6, 7, 8, 9, 10, 11])
        self.assertEqual(job_ids[10], 3)
        self.assertEqual(job_ids[11:], [12, 13])

    def test_deterministic_across_repeated_calls(self):
        specs = [(i, "0.9", True) for i in range(1, 6)] + [
            (i, "0.8", False) for i in range(6, 16)
        ]
        first = rank_with_sponsored_cap(_entries(specs))
        second = rank_with_sponsored_cap(_entries(specs))
        self.assertEqual(
            [e.item for e in first], [e.item for e in second]
        )


class Gate7Base(Gate4Base):
    """Shared fixture: candidate with Python+Django, fintech keywords."""

    def setUp(self):
        super().setUp()
        self.add_candidate_skill("Python")
        self.add_candidate_skill("Django")
        self.profile.extracted_domain_keywords = ["Fintech"]
        self.profile.total_experience_years = D("0")
        self.profile.save()

    def ingest(self, **over):
        return super().ingest(make_record(self.source, self.company, **over))

    def score_map(self):
        compute_and_persist_matches(self.profile.id)
        return {
            ms.job_id: ms for ms in MatchScore.objects.filter(candidate=self.profile)
        }


class TestOrganicUnchanged(Gate7Base):
    def test_no_sponsorship_base_equals_final(self):
        self.ingest(**_job("a", "https://acme.com/jobs/a"))
        self.ingest(
            **_job(
                "b",
                "https://acme.com/jobs/b",
                skills=["React"],
                description="Frontend role.",
            )
        )
        scores = self.score_map()
        self.assertEqual(len(scores), 2)
        for ms in scores.values():
            self.assertEqual(ms.base_score, ms.final_score)
            self.assertIsNotNone(ms.skill_similarity)
            self.assertIsNotNone(ms.experience_match)
            self.assertIsNotNone(ms.keyword_overlap)

    def test_ranking_order_unchanged_without_sponsorship(self):
        self.ingest(**_job("a", "https://acme.com/jobs/a"))
        self.ingest(
            **_job(
                "b",
                "https://acme.com/jobs/b",
                skills=["React"],
                description="Frontend role.",
            )
        )
        ranked = top_match_scores(self.profile)
        all_scores = list(MatchScore.objects.filter(candidate=self.profile))
        expected = sorted(all_scores, key=lambda ms: (-ms.final_score, ms.job_id))
        self.assertEqual(
            [ms.job_id for ms in ranked],
            [ms.job_id for ms in expected[: len(ranked)]],
        )


class TestBoostApplication(Gate7Base):
    def test_eligible_sponsored_job_gets_boost(self):
        self.ingest(**_job("a", "https://acme.com/jobs/a"))
        job = Job.objects.get(external_id="a")

        # Baseline organic run.
        compute_and_persist_matches(self.profile.id)
        organic = MatchScore.objects.get(candidate=self.profile, job=job)
        self.assertGreaterEqual(organic.base_score, SPONSORED_MIN_BASE_SCORE)

        # Enable sponsorship and recompute.
        Job.objects.filter(pk=job.pk).update(
            is_sponsored=True, sponsored_boost=D("0.10")
        )
        compute_and_persist_matches(self.profile.id)
        ms = MatchScore.objects.get(candidate=self.profile, job=job)

        # Organic score untouched; final = base + boost.
        self.assertEqual(ms.base_score, organic.base_score)
        self.assertEqual(ms.skill_similarity, organic.skill_similarity)
        self.assertEqual(ms.experience_match, organic.experience_match)
        self.assertEqual(ms.keyword_overlap, organic.keyword_overlap)
        self.assertEqual(
            ms.final_score, min(organic.base_score + D("0.10"), D("1.0000"))
        )
        self.assertGreater(ms.final_score, ms.base_score)

    def test_below_threshold_gets_no_boost(self):
        self.ingest(
            **_job(
                "low",
                "https://acme.com/jobs/low",
                skills=["Kubernetes"],
                description="Infrastructure platform work.",
            )
        )
        job = Job.objects.get(external_id="low")
        Job.objects.filter(pk=job.pk).update(
            is_sponsored=True, sponsored_boost=D("0.15")
        )
        scores = self.score_map()
        ms = scores[job.id]
        self.assertLess(ms.base_score, SPONSORED_MIN_BASE_SCORE)
        self.assertEqual(ms.final_score, ms.base_score)

    def test_ineligible_and_invalid_boost_data_fails_safe(self):
        variants = [
            ("notflag", False, D("0.10")),
            ("nullboost", True, None),
            ("toobig", True, D("0.20")),
            ("negative", True, D("-0.05")),
            ("zero", True, D("0.00")),
        ]
        for ext, flag, boost in variants:
            self.ingest(**_job(ext, f"https://acme.com/jobs/{ext}"))
            Job.objects.filter(external_id=ext).update(
                is_sponsored=flag, sponsored_boost=boost
            )
        scores = self.score_map()
        for ext, _flag, _boost in variants:
            job = Job.objects.get(external_id=ext)
            ms = scores[job.id]
            self.assertGreaterEqual(ms.base_score, SPONSORED_MIN_BASE_SCORE)
            self.assertEqual(ms.final_score, ms.base_score, msg=ext)


class TestSponsoredCapDB(Gate7Base):
    def _bulk_ingest(self, sponsored_ext_ids):
        records = [
            make_record(
                self.source,
                self.company,
                **_job(f"j{i:02d}", f"https://acme.com/jobs/j{i:02d}"),
            )
            for i in range(14)
        ]
        bulk_upsert_jobs(records)
        Job.objects.filter(external_id__in=sponsored_ext_ids).update(
            is_sponsored=True, sponsored_boost=D("0.10")
        )

    def test_cap_limits_sponsored_in_top10(self):
        # First four ingested (lowest job_ids) are sponsored; identical
        # inputs -> identical base scores, boosted finals outrank all
        # organic jobs and tie-break by job_id.
        self._bulk_ingest({"j00", "j01", "j02", "j03"})
        compute_and_persist_matches(self.profile.id)
        ranked = top_match_scores(self.profile)
        self.assertEqual(len(ranked), 14)
        self.assertEqual(sum(1 for ms in ranked[:10] if ms.job.is_sponsored), 2)
        self.assertTrue(ranked[0].job.is_sponsored)
        self.assertTrue(ranked[1].job.is_sponsored)
        self.assertFalse(any(ms.job.is_sponsored for ms in ranked[2:10]))
        # The deferred sponsored pair lands at positions 11-12.
        self.assertTrue(ranked[10].job.is_sponsored)
        self.assertTrue(ranked[11].job.is_sponsored)
        self.assertLess(ranked[10].job_id, ranked[11].job_id)

    def test_small_all_sponsored_feed_excludes_excess_db(self):
        # Strict cap end-to-end: 3 identical sponsored jobs, no organic
        # filler — only CAP sponsored may appear in the ranking.
        records = [
            make_record(
                self.source,
                self.company,
                **_job(f"s{i}", f"https://acme.com/jobs/s{i}"),
            )
            for i in range(3)
        ]
        bulk_upsert_jobs(records)
        Job.objects.update(is_sponsored=True, sponsored_boost=D("0.10"))
        compute_and_persist_matches(self.profile.id)
        ranked = top_match_scores(self.profile)
        self.assertEqual(len(ranked), SPONSORED_RANK_CAP)
        self.assertTrue(all(ms.job.is_sponsored for ms in ranked))
        # All three MatchScore rows still exist — exclusion is a
        # ranking-window rule, not data loss.
        self.assertEqual(MatchScore.objects.filter(candidate=self.profile).count(), 3)
        items = cache_service.get_top50_matches(self.profile.id)
        self.assertIsNotNone(items)
        assert items is not None
        self.assertEqual(len(items), SPONSORED_RANK_CAP)

    def test_top50_cache_matches_db_ranking_and_flags(self):
        self._bulk_ingest({"j00", "j01", "j02", "j03"})
        compute_and_persist_matches(self.profile.id)
        db_order = [ms.job_id for ms in top_match_scores(self.profile)]
        items = cache_service.get_top50_matches(self.profile.id)
        self.assertIsNotNone(items)
        assert items is not None
        self.assertEqual([i["job_id"] for i in items], db_order)
        by_id = {i["job_id"]: i for i in items}
        for ms in MatchScore.objects.filter(candidate=self.profile):
            self.assertEqual(by_id[ms.job_id]["is_sponsored"], ms.job.is_sponsored)
        # Individual payload also carries the flag.
        one = cache_service.get_match_score(self.profile.id, items[0]["job_id"])
        self.assertIsNotNone(one)
        assert one is not None
        self.assertIn("is_sponsored", one)


class TestEqualScoreSponsoredOrganic(Gate7Base):
    def test_equal_final_score_orders_by_job_id(self):
        # Force identical final_score on a sponsored and an organic job;
        # documented tie-break is job_id ascending regardless of flags.
        self.ingest(**_job("a", "https://acme.com/jobs/a"))
        self.ingest(
            **_job(
                "b",
                "https://acme.com/jobs/b",
                skills=["React"],
                description="Frontend role.",
            )
        )
        job_a = Job.objects.get(external_id="a")
        Job.objects.filter(pk=job_a.pk).update(
            is_sponsored=True, sponsored_boost=D("0.10")
        )
        compute_and_persist_matches(self.profile.id)
        MatchScore.objects.filter(candidate=self.profile).update(
            final_score=D("0.7500")
        )
        ranked = top_match_scores(self.profile)
        self.assertEqual(len(ranked), 2)
        self.assertEqual(
            [ms.job_id for ms in ranked], sorted(ms.job_id for ms in ranked)
        )


class TestSponsorshipAdminSurface(TestCase):
    def _request(self, has_perm: bool) -> SimpleNamespace:
        user = Mock()
        user.has_perm.return_value = has_perm
        return SimpleNamespace(user=user)

    def test_admin_cannot_create_or_delete_jobs(self):
        ma = JobAdmin(Job, django_admin.site)
        request = self._request(has_perm=True)
        self.assertFalse(ma.has_add_permission(request))
        self.assertFalse(ma.has_delete_permission(request))

    def test_change_permission_requires_change_job_perm(self):
        ma = JobAdmin(Job, django_admin.site)
        # Staff without api.change_job is denied.
        denied = self._request(has_perm=False)
        self.assertFalse(ma.has_change_permission(denied))
        # Staff with api.change_job is allowed.
        allowed = self._request(has_perm=True)
        self.assertTrue(ma.has_change_permission(allowed))
        allowed.user.has_perm.assert_called_with("api.change_job")

    def test_superuser_passes_via_django_permission_model(self):
        # Django's ModelBackend returns True for has_perm on superusers;
        # the admin delegates to user.has_perm, so a superuser (whose
        # has_perm returns True) is allowed while add/delete stay denied.
        ma = JobAdmin(Job, django_admin.site)
        superuser = Mock()
        superuser.has_perm.return_value = True
        request = SimpleNamespace(user=superuser)
        self.assertTrue(ma.has_change_permission(request))
        self.assertFalse(ma.has_add_permission(request))
        self.assertFalse(ma.has_delete_permission(request))

    def test_only_sponsorship_fields_editable(self):
        ma = JobAdmin(Job, django_admin.site)
        readonly = set(ma.readonly_fields)
        self.assertNotIn("is_sponsored", readonly)
        self.assertNotIn("sponsored_boost", readonly)
        for field in (
            "title",
            "description",
            "application_url",
            "is_active",
            "external_id",
        ):
            self.assertIn(field, readonly)

    def test_save_model_invalidates_only_on_sponsorship_change(self):
        ma = JobAdmin(Job, django_admin.site)
        obj = Mock()
        with patch.object(cache_service, "invalidate_job_caches") as inv:
            form = SimpleNamespace(changed_data={"is_sponsored"})
            ma.save_model(None, obj, form, change=True)
            inv.assert_called_once()
        with patch.object(cache_service, "invalidate_job_caches") as inv:
            form = SimpleNamespace(changed_data={"title"})
            ma.save_model(None, obj, form, change=True)
            inv.assert_not_called()
