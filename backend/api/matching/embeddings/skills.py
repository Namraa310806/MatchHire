"""Skill-set -> embedding index for the v1 experiment.

Represents a skill set as the L2-normalized mean of its canonical
skill-name embeddings (approved input representation: mean-pool per
skill). Canonicalization reuses ``normalize_skill_names`` — the same
fixed-vocabulary alias resolution as the TF-IDF matcher — so unknown
skills are dropped identically and no alias logic is duplicated.

Empty-after-normalization skill sets map to the zero vector; cosine
similarity with anything is then 0.0 (documented edge-case contract).

``fit()`` batch-encodes the UNION of canonical skill names across a
collection of skill sets in a single provider call — this is the
experiment's analogue of "pre-computed job embeddings": with the
fixed ~587-term vocabulary the unique-text corpus is small and bounded
even for 20,000 jobs. Vectors are cached per canonical skill name and
per frozenset, so repeated lookups never re-embed.
"""

from collections.abc import Iterable

from api.matching.embeddings.provider import EmbeddingProvider
from api.matching.embeddings.vectors import (
    Vector,
    cosine_similarity,
    l2_normalize,
    mean_pool,
    zero_vector,
)
from api.matching.tfidf import normalize_skill_names


class SkillEmbeddingIndex:
    """Caches per-skill vectors and pooled skill-set vectors.

    Construct with a provider, optionally ``fit()`` over the job skill
    corpus, then call ``vector_for`` / ``similarity``.
    """

    def __init__(self, provider: EmbeddingProvider) -> None:
        self._provider = provider
        self._skill_vectors: dict[str, Vector] = {}
        self._set_vectors: dict[frozenset[str], Vector] = {}
        self._dimension: int | None = None

    @property
    def model_name(self) -> str:
        return self._provider.model_name

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            self._dimension = self._provider.dimension
        return self._dimension

    @property
    def fitted_skill_count(self) -> int:
        """Number of distinct canonical skills embedded so far."""
        return len(self._skill_vectors)

    @property
    def fitted_set_count(self) -> int:
        return len(self._set_vectors)

    def _ensure_dimension(self) -> int:
        return self.dimension

    def _embed_missing(self, canonical_names: Iterable[str]) -> None:
        """Embed canonical skill names not yet cached (batched)."""
        missing = [n for n in canonical_names if n not in self._skill_vectors]
        if not missing:
            return
        dim = self._ensure_dimension()
        vectors = self._provider.embed_texts(missing)
        if len(vectors) != len(missing):
            raise ValueError(
                f"provider returned {len(vectors)} vectors for {len(missing)} texts"
            )
        for name, vec in zip(missing, vectors, strict=True):
            if len(vec) != dim:
                raise ValueError(f"provider dimension {len(vec)} != declared {dim}")
            self._skill_vectors[name] = vec

    def fit(self, skill_sets: Iterable[Iterable[str]]) -> "SkillEmbeddingIndex":
        """Pre-embed the union of canonical skills across ``skill_sets``.

        One batched provider call for all distinct canonical names —
        the experiment's stand-in for ingestion-time job embeddings
        (kept in memory only; nothing is persisted).
        """
        union: set[str] = set()
        for skill_names in skill_sets:
            union.update(normalize_skill_names(skill_names))
        self._embed_missing(sorted(union))
        return self

    def vector_for(self, skill_names: Iterable[str]) -> Vector:
        """Mean-pooled, L2-normalized embedding of a skill set.

        Returns the zero vector when nothing survives canonicalization.
        Results are cached by canonical frozenset — deterministic and
        allocation-free on repeat lookups.
        """
        canonical = normalize_skill_names(skill_names)
        cached = self._set_vectors.get(canonical)
        if cached is not None:
            return cached

        if not canonical:
            vec = zero_vector(self._ensure_dimension())
        else:
            self._embed_missing(canonical)
            dim = self._ensure_dimension()
            pooled = mean_pool(
                [self._skill_vectors[name] for name in sorted(canonical)], dim
            )
            vec = l2_normalize(pooled)
        self._set_vectors[canonical] = vec
        return vec

    def similarity(self, skills_a: Iterable[str], skills_b: Iterable[str]) -> float:
        """Cosine similarity between two skill sets' pooled embeddings."""
        return cosine_similarity(self.vector_for(skills_a), self.vector_for(skills_b))
