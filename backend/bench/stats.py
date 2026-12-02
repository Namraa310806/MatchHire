"""Latency statistics for the benchmark harness.

Percentile method: nearest-rank on the sorted samples —
``index = ceil(p/100 * n) - 1``. This is the simplest defensible
method for small samples and is documented here so results are
reproducible.

Reporting policy (per gate requirements): p95 is reported only when
``n >= 20`` and p99 only when ``n >= 100``; below those thresholds the
percentile is ``None`` rather than a misleadingly precise number.
"""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

MIN_SAMPLES_P95 = 20
MIN_SAMPLES_P99 = 100


@dataclass(frozen=True)
class LatencySummary:
    """Summary statistics over per-iteration latencies (milliseconds)."""

    count: int
    min_ms: float
    max_ms: float
    mean_ms: float
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None
    total_ms: float

    def to_dict(self) -> dict:
        return {
            "count": self.count,
            "min_ms": self.min_ms,
            "max_ms": self.max_ms,
            "mean_ms": self.mean_ms,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "p99_ms": self.p99_ms,
            "total_ms": self.total_ms,
        }


def percentile_nearest_rank(sorted_samples: Sequence[float], p: float) -> float:
    """Nearest-rank percentile of an ascending-sorted sample list.

    ``p`` is in [0, 100]. Returns the smallest sample whose rank is at
    least ``ceil(p/100 * n)``.
    """
    if not sorted_samples:
        raise ValueError("percentile requires at least one sample")
    if not 0.0 <= p <= 100.0:
        raise ValueError(f"percentile must be in [0, 100], got {p}")
    n = len(sorted_samples)
    rank = max(1, math.ceil(p / 100.0 * n))
    return sorted_samples[rank - 1]


def summarize_latencies(samples_ms: Sequence[float]) -> LatencySummary:
    """Summarize per-iteration latencies.

    Percentiles are gated by sample count: p50 needs >= 2 samples to be
    interesting but is always reported when n >= 1 (it equals the single
    sample for n == 1); p95 needs >= 20; p99 needs >= 100.
    """
    if not samples_ms:
        raise ValueError("cannot summarize zero samples")
    ordered = sorted(samples_ms)
    n = len(ordered)
    return LatencySummary(
        count=n,
        min_ms=ordered[0],
        max_ms=ordered[-1],
        mean_ms=statistics.fmean(ordered),
        p50_ms=percentile_nearest_rank(ordered, 50.0) if n >= 1 else None,
        p95_ms=(
            percentile_nearest_rank(ordered, 95.0) if n >= MIN_SAMPLES_P95 else None
        ),
        p99_ms=(
            percentile_nearest_rank(ordered, 99.0) if n >= MIN_SAMPLES_P99 else None
        ),
        total_ms=sum(ordered),
    )


def throughput_per_second(total_work: float, total_seconds: float) -> float:
    """Work items per second; ``total_seconds`` must be > 0."""
    if total_seconds <= 0:
        raise ValueError("total_seconds must be positive")
    return total_work / total_seconds
