"""Dense-vector primitives for the embedding matcher experiment.

Pure Python, no NumPy, no I/O — vectors are immutable
``tuple[float, ...]`` so callers cannot mutate shared state through
them. These helpers are shared by every embedding provider and by the
skill-set pooling logic in ``api.matching.embeddings.skills``.
"""

import math
from collections.abc import Sequence

Vector = tuple[float, ...]


def as_vector(values: Sequence[float]) -> Vector:
    """Coerce a sequence of numbers into an immutable float vector.

    Raises:
        TypeError: if a non-numeric element is supplied.
        ValueError: if the vector is empty or contains a non-finite
            value (NaN/inf).
    """
    out = []
    for i, value in enumerate(values):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(
                f"vector element {i} must be a real number, got {type(value).__name__}"
            )
        f = float(value)
        if not math.isfinite(f):
            raise ValueError(f"vector element {i} must be finite, got {f}")
        out.append(f)
    if not out:
        raise ValueError("vector must not be empty")
    return tuple(out)


def zero_vector(dimension: int) -> Vector:
    """The all-zeros vector of ``dimension`` (used for empty inputs)."""
    if dimension <= 0:
        raise ValueError("dimension must be positive")
    return (0.0,) * dimension


def l2_normalize(vector: Vector) -> Vector:
    """Return the L2-normalized vector; zero vector maps to itself.

    A zero vector is returned unchanged (documented convention: empty
    skill sets embed to the zero vector and cosine with anything is
    0.0). The result is a NEW tuple — the input is never mutated.
    """
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0.0:
        return vector
    inv = 1.0 / norm
    return tuple(v * inv for v in vector)


def mean_pool(vectors: Sequence[Vector], dimension: int) -> Vector:
    """Element-wise mean of equally-sized vectors.

    ``dimension`` is required so an empty ``vectors`` sequence yields a
    zero vector of the right size rather than an ambiguous empty tuple.
    """
    if dimension <= 0:
        raise ValueError("dimension must be positive")
    if not vectors:
        return zero_vector(dimension)
    for v in vectors:
        if len(v) != dimension:
            raise ValueError(f"dimension mismatch: expected {dimension}, got {len(v)}")
    inv_n = 1.0 / len(vectors)
    pooled = [0.0] * dimension
    for vec in vectors:
        for i, value in enumerate(vec):
            pooled[i] += value
    return tuple(v * inv_n for v in pooled)


def cosine_similarity(v1: Vector, v2: Vector) -> float:
    """Cosine similarity between two dense vectors.

    Returns 0.0 when either vector is the zero vector (never NaN).
    Raises ``ValueError`` on dimension mismatch or non-finite elements.
    Result is clamped to [0.0, 1.0] — embeddings can in principle be
    negative, so the lower clamp also absorbs -epsilon rounding; it
    cannot mask real signal because the mathematical range is [-1, 1]
    and callers treat similarity as a non-negative score.
    """
    if len(v1) != len(v2):
        raise ValueError(f"dimension mismatch: {len(v1)} vs {len(v2)}")
    dot = 0.0
    n1 = 0.0
    n2 = 0.0
    for a, b in zip(v1, v2, strict=True):
        if not (math.isfinite(a) and math.isfinite(b)):
            raise ValueError("vectors must contain only finite values")
        dot += a * b
        n1 += a * a
        n2 += b * b
    if n1 == 0.0 or n2 == 0.0:
        return 0.0
    return min(max(dot / (math.sqrt(n1) * math.sqrt(n2)), -1.0), 1.0)
