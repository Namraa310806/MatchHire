"""Embedding matcher v1 — Phase 4 Gate 8 EXPERIMENT.

Isolated, explicitly opt-in alternative to the TF-IDF ``skill_similarity``
signal. Nothing in this package is imported by the default matching
path; the production matcher remains the pure-Python TF-IDF engine in
``api.matching``. The sentence-transformers provider loads its model
lazily, only when this experiment is actually used.
"""

from api.matching.embeddings.matcher import (
    embedding_skill_similarity,
    match_v1,
    score_batch_v1,
)
from api.matching.embeddings.provider import EmbeddingProvider
from api.matching.embeddings.sentence_transformers import (
    DEFAULT_MODEL_NAME,
    SentenceTransformerProvider,
    get_default_provider,
    model_load_seconds,
)
from api.matching.embeddings.skills import SkillEmbeddingIndex
from api.matching.embeddings.vectors import (
    Vector,
    as_vector,
    cosine_similarity,
    l2_normalize,
    mean_pool,
    zero_vector,
)

__all__ = [
    "DEFAULT_MODEL_NAME",
    "EmbeddingProvider",
    "SentenceTransformerProvider",
    "SkillEmbeddingIndex",
    "Vector",
    "as_vector",
    "cosine_similarity",
    "embedding_skill_similarity",
    "get_default_provider",
    "l2_normalize",
    "match_v1",
    "mean_pool",
    "model_load_seconds",
    "score_batch_v1",
    "zero_vector",
]
