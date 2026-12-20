"""sentence-transformers provider for the v1 embedding experiment.

Wraps ``sentence-transformers/all-MiniLM-L6-v2`` (CPU) behind the
``EmbeddingProvider`` protocol. The heavy imports and the model load
are LAZY: importing this module does not import torch or download
weights, and the model is only constructed on first use. This keeps
the default (TF-IDF) matching path free of the new dependency — the
model never loads when ``MATCHER_SKILL_SIGNAL`` is not ``embedding``.

First ``embed_texts``/``dimension`` access downloads the model weights
from HuggingFace (~90 MB) into the local HF cache — a one-time
network call in experiment/benchmark contexts only. Normal matching,
tests, and ingestion never reach this code unless the flag selects it.
"""

import time
from collections.abc import Sequence
from typing import Any

from api.matching.embeddings.provider import EmbeddingProvider
from api.matching.embeddings.vectors import Vector, as_vector, l2_normalize

DEFAULT_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

# Module-level cache: the model is process-wide, loaded at most once.
_model: Any = None
_model_name: str = ""
_load_seconds: float = 0.0


def _load_model(model_name: str) -> Any:
    """Construct the SentenceTransformer on CPU (first call only)."""
    global _model, _model_name, _load_seconds
    if _model is not None and _model_name == model_name:
        return _model
    # Lazy imports: torch/transformers are only needed for the
    # embedding experiment path.
    from sentence_transformers import SentenceTransformer

    start = time.perf_counter()
    _model = SentenceTransformer(model_name, device="cpu")
    _load_seconds = time.perf_counter() - start
    _model_name = model_name
    return _model


def load_model(model_name: str = DEFAULT_MODEL_NAME) -> Any:
    """Public alias for ``_load_model`` (benchmarks measure load time)."""
    return _load_model(model_name)


def model_load_seconds() -> float | None:
    """Seconds the current process spent loading the model, if loaded."""
    return _load_seconds if _model is not None else None


def reset_model_cache() -> None:
    """Drop the cached model (tests / memory measurement only)."""
    global _model, _model_name, _load_seconds
    _model = None
    _model_name = ""
    _load_seconds = 0.0


class SentenceTransformerProvider:
    """``EmbeddingProvider`` backed by a local sentence-transformers model.

    Vectors are L2-normalized at encode time (``normalize_embeddings``)
    and returned as immutable tuples.
    """

    def __init__(self, model_name: str = DEFAULT_MODEL_NAME) -> None:
        self._model_name = model_name

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        model = _load_model(self._model_name)
        getter = getattr(
            model, "get_embedding_dimension", model.get_sentence_embedding_dimension
        )
        return int(getter())

    def embed_texts(self, texts: Sequence[str]) -> list[Vector]:
        """Encode texts on CPU; returns normalized float tuples."""
        if not texts:
            return []
        model = _load_model(self._model_name)
        encoded = model.encode(
            list(texts),
            batch_size=64,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return [l2_normalize(as_vector(row.tolist())) for row in encoded]


def get_default_provider() -> EmbeddingProvider:
    """The experiment's default provider (playbook-specified model)."""
    return SentenceTransformerProvider()
