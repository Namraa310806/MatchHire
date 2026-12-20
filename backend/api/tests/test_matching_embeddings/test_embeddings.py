"""Gate-8 embedding experiment tests — deterministic fake provider only.

NO test in this file loads sentence-transformers, torch, or touches
the network: a hash-based ``EmbeddingProvider`` supplies fixed-size
deterministic vectors. The real model is exercised only by the eval
and bench entry points (documented in docs/EMBEDDING_EXPERIMENT.md).
"""

import hashlib
import sys
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from api.matching import (
    CandidateInput,
    JobInput,
    MatchResult,
)
from api.matching.embeddings import (
    SkillEmbeddingIndex,
    cosine_similarity,
    embedding_skill_similarity,
    l2_normalize,
    match_v1,
    score_batch_v1,
)
from api.matching.embeddings.provider import EmbeddingProvider
from api.matching.embeddings.vectors import (
    as_vector,
    mean_pool,
    zero_vector,
)

User = get_user_model()


class HashEmbeddingProvider:
    """Deterministic EmbeddingProvider: sha256(text) -> fixed-dim floats.

    Stable across runs and machines (hash-based, no RNG). Vectors are
    in [-1, 1) — NOT normalized — so pooling/normalization paths are
    genuinely exercised.
    """

    model_name = "hash-embedding-test-v1"

    def __init__(self, dimension: int = 32) -> None:
        self._dimension = dimension
        self.embed_calls: list[list[str]] = []

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_texts(self, texts) -> list[tuple[float, ...]]:
        texts = list(texts)
        self.embed_calls.append(texts)
        return [self._embed(t) for t in texts]

    def _embed(self, text: str) -> tuple[float, ...]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return tuple(
            (digest[i % len(digest)] / 127.5) - 1.0 for i in range(self._dimension)
        )


class WrongDimProvider(HashEmbeddingProvider):
    """Provider whose vectors disagree with its declared dimension."""

    @property
    def dimension(self) -> int:
        return self._dimension + 1


@pytest.fixture
def provider() -> HashEmbeddingProvider:
    return HashEmbeddingProvider()


@pytest.fixture
def index(provider) -> SkillEmbeddingIndex:
    return SkillEmbeddingIndex(provider)


# ---------------------------------------------------------------------------
# vectors.py primitives
# ---------------------------------------------------------------------------


class TestVectorPrimitives:
    def test_l2_normalize_unit_vector(self):
        v = l2_normalize((3.0, 4.0))
        assert v == pytest.approx((0.6, 0.8))
        assert sum(x * x for x in v) == pytest.approx(1.0)

    def test_l2_normalize_zero_vector_returns_zero(self):
        z = zero_vector(4)
        assert l2_normalize(z) == z

    def test_l2_normalize_does_not_mutate_input(self):
        original = (3.0, 4.0)
        l2_normalize(original)
        assert original == (3.0, 4.0)  # tuples immutable; contract check

    def test_as_vector_rejects_non_finite(self):
        with pytest.raises(ValueError):
            as_vector([1.0, float("nan")])
        with pytest.raises(ValueError):
            as_vector([1.0, float("inf")])

    def test_as_vector_rejects_non_numeric_and_empty(self):
        with pytest.raises(TypeError):
            as_vector([1.0, "x"])
        with pytest.raises(TypeError):
            as_vector([1.0, True])
        with pytest.raises(ValueError):
            as_vector([])

    def test_cosine_symmetry(self):
        a, b = (1.0, 2.0, 3.0), (-1.0, 0.5, 2.0)
        assert cosine_similarity(a, b) == cosine_similarity(b, a)

    def test_cosine_bounds_and_finite(self):
        a, b = (1.0, -2.0, 0.5), (0.3, 1.0, -1.0)
        s = cosine_similarity(a, b)
        assert -1.0 <= s <= 1.0
        assert s == s  # not NaN

    def test_cosine_identical_is_one(self):
        v = (0.2, -0.7, 1.3, 0.0)
        assert cosine_similarity(v, v) == pytest.approx(1.0)

    def test_cosine_opposite_is_minus_one(self):
        v = (1.0, -2.0, 0.5)
        assert cosine_similarity(v, tuple(-x for x in v)) == pytest.approx(-1.0)

    def test_cosine_zero_vector_returns_zero(self):
        assert cosine_similarity(zero_vector(3), (1.0, 0.0, 0.0)) == 0.0
        assert cosine_similarity((1.0, 0.0, 0.0), zero_vector(3)) == 0.0
        assert cosine_similarity(zero_vector(3), zero_vector(3)) == 0.0

    def test_cosine_dimension_mismatch_raises(self):
        with pytest.raises(ValueError, match="dimension mismatch"):
            cosine_similarity((1.0, 0.0), (1.0, 0.0, 0.0))

    def test_cosine_non_finite_raises(self):
        with pytest.raises(ValueError, match="finite"):
            cosine_similarity((1.0, float("nan")), (1.0, 0.0))

    def test_mean_pool_averages(self):
        pooled = mean_pool([(2.0, 0.0), (0.0, 4.0)], 2)
        assert pooled == pytest.approx((1.0, 2.0))

    def test_mean_pool_empty_is_zero_vector(self):
        assert mean_pool([], 3) == (0.0, 0.0, 0.0)

    def test_mean_pool_dimension_mismatch_raises(self):
        with pytest.raises(ValueError, match="dimension mismatch"):
            mean_pool([(1.0, 0.0), (1.0, 0.0, 0.0)], 2)


# ---------------------------------------------------------------------------
# SkillEmbeddingIndex
# ---------------------------------------------------------------------------


class TestSkillEmbeddingIndex:
    def test_empty_skill_set_is_zero_vector(self, index):
        vec = index.vector_for(())
        assert vec == zero_vector(index.dimension)
        assert index.similarity((), ("Python",)) == 0.0

    def test_unknown_only_skills_are_empty(self, index):
        # Terms outside the fixed vocabulary normalize to empty.
        assert index.vector_for(["not-a-real-skill-xyz"]) == zero_vector(
            index.dimension
        )

    def test_identical_skill_sets_similarity_one(self, index):
        skills = ["Python", "Django", "PostgreSQL"]
        assert index.similarity(skills, skills) == pytest.approx(1.0)

    def test_order_and_duplicates_do_not_change_vector(self, index):
        a = index.vector_for(["Python", "Django", "React"])
        b = index.vector_for(["React", "Python", "Django", "Python"])
        assert a == b

    def test_aliases_resolve_to_same_vector(self, index):
        # "js" is an alias of JavaScript in the fixed vocabulary.
        canonical = index.vector_for(["JavaScript"])
        aliased = index.vector_for(["js"])
        assert canonical == aliased

    def test_deterministic_across_indexes(self, provider):
        idx1 = SkillEmbeddingIndex(provider)
        idx2 = SkillEmbeddingIndex(provider)
        skills = ["Python", "Kubernetes", "AWS"]
        assert idx1.vector_for(skills) == idx2.vector_for(skills)

    def test_repeat_lookup_returns_cached_vector(self, index):
        skills = ["Python", "Django"]
        v1 = index.vector_for(skills)
        v2 = index.vector_for(skills)
        assert v1 is v2  # frozenset cache hit — same object

    def test_fit_batch_embeds_union_once(self, provider):
        idx = SkillEmbeddingIndex(provider)
        idx.fit([["Python", "Django"], ["React", "Node.js"], ["Python"]])
        # One batched embed_texts call for all distinct canonical names.
        assert len(provider.embed_calls) == 1
        assert idx.fitted_skill_count > 0
        # Lookups for fitted skills need no further provider calls.
        idx.vector_for(["Python", "Django"])
        idx.vector_for(["React"])
        assert len(provider.embed_calls) == 1

    def test_on_demand_embedding_without_fit(self, provider):
        idx = SkillEmbeddingIndex(provider)
        vec = idx.vector_for(["Python"])
        assert len(vec) == provider.dimension
        assert len(provider.embed_calls) == 1

    def test_dimension_mismatch_from_provider_raises(self):
        idx = SkillEmbeddingIndex(WrongDimProvider())
        with pytest.raises(ValueError, match="dimension"):
            idx.vector_for(["Python"])

    def test_caller_inputs_not_mutated(self, index):
        skills = ["Python", "Django"]
        snapshot = list(skills)
        index.vector_for(skills)
        assert skills == snapshot

    def test_provider_is_protocol(self, provider):
        assert isinstance(provider, EmbeddingProvider)


# ---------------------------------------------------------------------------
# match_v1 / score_batch_v1
# ---------------------------------------------------------------------------


def _cand(skills=(), yoe=None, kws=()):
    return CandidateInput.from_iterables(
        skills=skills, domain_keywords=kws, total_experience_years=yoe
    )


def _job(skills=(), min_y=None, max_y=None, kws=()):
    return JobInput.from_iterables(
        skills=skills,
        domain_keywords=kws,
        experience_min_years=min_y,
        experience_max_years=max_y,
    )


class TestMatchV1:
    def test_identical_skills_full_match_components(self, index):
        skills = ["Python", "Django", "PostgreSQL"]
        result = match_v1(_cand(skills), _job(skills), index=index)
        assert isinstance(result, MatchResult)
        assert result.skill_similarity == pytest.approx(1.0)
        # No experience requirement + no keywords -> exp=1.0, kw=0.0
        assert result.experience_match == pytest.approx(1.0)
        assert result.keyword_overlap == pytest.approx(0.0)
        assert result.total_score == pytest.approx(0.5 + 0.3)

    def test_total_is_weighted_sum_and_bounded(self, index):
        result = match_v1(
            _cand(["Python"], yoe=2.0, kws=["fintech"]),
            _job(["Django"], min_y=1.0, kws=["fintech"]),
            index=index,
        )
        expected = (
            0.5 * result.skill_similarity
            + 0.3 * result.experience_match
            + 0.2 * result.keyword_overlap
        )
        assert result.total_score == pytest.approx(expected)
        for v in (
            result.total_score,
            result.skill_similarity,
            result.experience_match,
            result.keyword_overlap,
        ):
            assert 0.0 <= v <= 1.0

    def test_empty_skills_both_sides_similarity_zero(self, index):
        result = match_v1(_cand(()), _job(()), index=index)
        assert result.skill_similarity == 0.0

    def test_experience_and_keyword_match_v0(self, index):
        # Components other than skill similarity must be identical to v0.
        from api.matching import experience_match, keyword_overlap

        cand = _cand(["Python"], yoe=1.0, kws=["fintech", "saas"])
        job = _job(["Django"], min_y=2.0, max_y=5.0, kws=["fintech"])
        result = match_v1(cand, job, index=index)
        assert result.experience_match == experience_match(1.0, 2.0, 5.0)
        assert result.keyword_overlap == keyword_overlap(
            cand.domain_keywords, job.domain_keywords
        )

    def test_embedding_skill_similarity_clamped(self, index):
        sim = embedding_skill_similarity(["Python"], ["JavaScript"], index)
        assert 0.0 <= sim <= 1.0

    def test_score_batch_v1_deterministic_ordering(self, index):
        cand = _cand(["Python", "Django"])
        jobs = [
            (3, _job(["React"])),
            (1, _job(["Python", "Django"])),
            (2, _job(["Kubernetes"])),
        ]
        r1 = score_batch_v1(cand, jobs, index)
        r2 = score_batch_v1(cand, jobs, index)
        assert [s.job_id for s in r1] == [s.job_id for s in r2]
        # Best skill overlap first; ties (if any) by job_id ascending.
        scores = [(s.result.total_score, s.job_id) for s in r1]
        for i in range(len(scores) - 1):
            s1, j1 = scores[i]
            s2, j2 = scores[i + 1]
            assert s1 > s2 or (s1 == s2 and j1 < j2)
        # Identical skill sets must outrank disjoint ones under v1.
        assert r1[0].job_id == 1

    def test_score_batch_v1_empty_jobs(self, index):
        assert score_batch_v1(_cand(["Python"]), [], index) == []


# ---------------------------------------------------------------------------
# Feature flag: default path unchanged, embedding path opt-in
# ---------------------------------------------------------------------------


def _make_profile_with_job():
    from api.ingestion.persistence import bulk_upsert_jobs
    from api.ingestion.record import JobRecord
    from api.models import (
        CandidateProfile,
        CandidateSkill,
        Company,
        IngestionSource,
        Skill,
    )

    company = Company.objects.create(name="Acme")
    source = IngestionSource.objects.create(
        company=company,
        name="Career Page",
        source_type="career_page",
        base_url="https://acme.com",
        scraper_class="FakeScraper",
    )
    for name in ("Python", "Django", "React"):
        Skill.objects.get_or_create(name=name, defaults={"category": "programming"})
    user = User.objects.create_user(email="c@x.com", password="x")
    profile = CandidateProfile.objects.create(user=user)
    CandidateSkill.objects.create(
        candidate=profile, skill=Skill.objects.get(name="Python")
    )
    record = JobRecord(
        source_id=source.id,
        company_id=company.id,
        external_id="j1",
        title="Backend Engineer",
        description="We need Python and Django.",
        requirements=None,
        location="Bangalore",
        application_url="https://acme.com/jobs/j1",
        posted_date=None,
        remote_type=None,
        role_type=None,
        experience_min_years=None,
        experience_max_years=None,
        salary_min=None,
        salary_max=None,
        salary_currency="INR",
        skills=["Python", "Django"],
        required_yoe=None,
    )
    bulk_upsert_jobs([record])
    return profile


class TestFeatureFlag(TestCase):
    def setUp(self):
        self.profile = _make_profile_with_job()

    def test_default_signal_is_tfidf(self):
        from django.conf import settings

        assert settings.MATCHER_SKILL_SIGNAL == "tfidf"

    def test_default_path_uses_tfidf_and_loads_no_model(self):
        from api.matching import TfidfVectorizer
        from api.matching_service import score_candidate_for_jobs

        ctx, scored = score_candidate_for_jobs(self.profile)
        assert isinstance(ctx, TfidfVectorizer)
        assert scored
        # The heavy embedding stack must NOT be imported on the default
        # path (lazy-loading contract).
        assert "torch" not in sys.modules
        assert "sentence_transformers" not in sys.modules

    @override_settings(MATCHER_SKILL_SIGNAL="embedding")
    def test_embedding_flag_uses_index_and_fake_provider(self):
        from api.matching.embeddings import SkillEmbeddingIndex
        from api.matching_service import _scoring_context_meta, score_candidate_for_jobs

        fake = HashEmbeddingProvider()
        with patch(
            "api.matching.embeddings.SentenceTransformerProvider",
            side_effect=lambda **kwargs: fake,
        ):
            ctx, scored = score_candidate_for_jobs(self.profile)
        assert isinstance(ctx, SkillEmbeddingIndex)
        assert scored
        for s in scored:
            assert 0.0 <= s.result.total_score <= 1.0
        meta = _scoring_context_meta(ctx)
        assert meta["skill_signal"] == "embedding"
        assert meta["embedding_model"] == fake.model_name
