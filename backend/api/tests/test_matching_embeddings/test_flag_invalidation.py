"""Matcher-configuration invalidation tests (post-Gate-8 audit).

Proves that flipping ``MATCHER_SKILL_SIGNAL`` or
``MATCHER_EMBEDDING_MODEL`` invalidates match-cache payloads and the
within-run input fingerprint, so scores computed by one matcher
configuration can never be served under another. All tests use the
locmem cache and Django's test DB — no model, no network.
"""

import json
from decimal import Decimal

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from api import cache_service
from api.matching_service import _input_fingerprint
from api.models import Job, MatchScore
from api.tests.test_gate4.test_gate4 import Gate4Base, make_record


def _fake_score(candidate_id: int, job_id: int) -> MatchScore:
    """Unsaved MatchScore — cache payloads never hit the DB."""
    return MatchScore(
        candidate_id=candidate_id,
        job_id=job_id,
        base_score=Decimal("0.5000"),
        final_score=Decimal("0.5000"),
        skill_similarity=Decimal("0.5"),
        experience_match=Decimal("0.5"),
        keyword_overlap=Decimal("0.5"),
    )


def _store(candidate_id: int = 1) -> None:
    cache_service.store_match_results(
        candidate_id,
        cache_service.MatchGenerations(0, 0),
        [_fake_score(candidate_id, 5)],
        score_epoch=0,
        sponsored_job_ids=set(),
    )


class MatcherIdentityTests(SimpleTestCase):
    def test_default_is_tfidf(self):
        self.assertEqual(cache_service.matcher_identity(), "tfidf")

    @override_settings(MATCHER_SKILL_SIGNAL="embedding")
    def test_embedding_identity_includes_model(self):
        self.assertEqual(
            cache_service.matcher_identity(),
            "embedding:sentence-transformers/all-MiniLM-L6-v2",
        )

    @override_settings(
        MATCHER_SKILL_SIGNAL="embedding",
        MATCHER_EMBEDDING_MODEL="sentence-transformers/all-MiniLM-L6-v2",
    )
    def test_embedding_identity_uses_configured_model(self):
        self.assertEqual(
            cache_service.matcher_identity(),
            "embedding:sentence-transformers/all-MiniLM-L6-v2",
        )

    @override_settings(
        MATCHER_SKILL_SIGNAL="embedding",
        MATCHER_EMBEDDING_MODEL="custom/model-v2",
    )
    def test_model_swap_changes_identity(self):
        self.assertEqual(
            cache_service.matcher_identity(), "embedding:custom/model-v2"
        )


class MatchCacheMatcherIsolationTests(SimpleTestCase):
    """Payloads written under one matcher config are misses under another."""

    def setUp(self):
        cache.clear()

    def test_tfidf_payload_misses_under_embedding_flag(self):
        _store()
        self.assertIsNotNone(cache_service.get_match_score(1, 5))
        self.assertIsNotNone(cache_service.get_top50_matches(1))
        with override_settings(MATCHER_SKILL_SIGNAL="embedding"):
            self.assertIsNone(cache_service.get_match_score(1, 5))
            self.assertIsNone(cache_service.get_top50_matches(1))

    def test_embedding_payload_misses_under_tfidf(self):
        with override_settings(MATCHER_SKILL_SIGNAL="embedding"):
            _store()
            self.assertIsNotNone(cache_service.get_match_score(1, 5))
        # Back on the default config the embedding payload is stale.
        self.assertIsNone(cache_service.get_match_score(1, 5))
        self.assertIsNone(cache_service.get_top50_matches(1))

    def test_model_change_invalidates_embedding_payloads(self):
        with override_settings(
            MATCHER_SKILL_SIGNAL="embedding",
            MATCHER_EMBEDDING_MODEL="model-a",
        ):
            _store()
            self.assertIsNotNone(cache_service.get_match_score(1, 5))
        with override_settings(
            MATCHER_SKILL_SIGNAL="embedding",
            MATCHER_EMBEDDING_MODEL="model-b",
        ):
            self.assertIsNone(cache_service.get_match_score(1, 5))
            self.assertIsNone(cache_service.get_top50_matches(1))

    def test_same_config_still_hits(self):
        """Control: unchanged configuration serves cached payloads."""
        _store()
        self.assertIsNotNone(cache_service.get_match_score(1, 5))
        self.assertIsNotNone(cache_service.get_top50_matches(1))

    def test_legacy_payload_without_matcher_identity_is_miss(self):
        """Pre-audit payloads (no ``m`` stamp) degrade to misses once."""
        _store()
        key = cache_service._match_score_key(1, 5)
        raw = cache.get(key)
        payload = json.loads(raw)
        payload["gen"].pop("m", None)
        cache.set(key, json.dumps(payload), timeout=3600)
        self.assertIsNone(cache_service.get_match_score(1, 5))


class InputFingerprintMatcherTests(Gate4Base):
    """``_input_fingerprint`` must change when matcher config changes."""

    def _fingerprint(self):
        self.ingest(make_record(self.source, self.company))
        return _input_fingerprint(self.profile, list(Job.objects.all()))

    def test_fingerprint_includes_matcher_identity(self):
        base = self._fingerprint()
        with override_settings(MATCHER_SKILL_SIGNAL="embedding"):
            self.assertNotEqual(self._fingerprint(), base)

    def test_fingerprint_changes_on_model_swap(self):
        with override_settings(
            MATCHER_SKILL_SIGNAL="embedding",
            MATCHER_EMBEDDING_MODEL="model-a",
        ):
            fp_a = self._fingerprint()
        with override_settings(
            MATCHER_SKILL_SIGNAL="embedding",
            MATCHER_EMBEDDING_MODEL="model-b",
        ):
            self.assertNotEqual(self._fingerprint(), fp_a)

    def test_fingerprint_stable_under_unchanged_config(self):
        self.assertEqual(self._fingerprint(), self._fingerprint())
