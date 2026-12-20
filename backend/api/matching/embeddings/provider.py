"""Embedding provider contract for the v1 skill-similarity experiment.

A provider turns raw text (canonical skill names) into dense vectors.
The interface is deliberately tiny so the experiment can run against
the real sentence-transformers model in evaluation/benchmarks while
unit tests substitute a deterministic in-memory provider — no test
ever loads a model or touches the network.
"""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from api.matching.embeddings.vectors import Vector


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Text -> dense vector encoder.

    Implementations must be deterministic: identical input texts in
    identical order produce identical vectors. ``embed_texts`` must
    preserve input order and return exactly one vector per input.
    """

    @property
    def model_name(self) -> str:
        """Stable identifier of the model/provider (for reports)."""
        ...

    @property
    def dimension(self) -> int:
        """Vector dimensionality. May trigger lazy model loading."""
        ...

    def embed_texts(self, texts: Sequence[str]) -> list[Vector]:
        """Embed a batch of texts; order preserved, one vector each."""
        ...
