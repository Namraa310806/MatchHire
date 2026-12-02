"""Benchmark execution harness.

A ``Benchmark`` wraps a zero-argument callable plus warmup/iteration
counts. ``run_benchmark`` performs warmup iterations first (results
discarded), then times each measured iteration with
``time.perf_counter()``. Workload generation and any setup happen in
the caller BEFORE ``run_benchmark`` is invoked — timed sections contain
only the code under measurement.

``unit`` declares what one timed iteration represents so throughput can
be computed honestly (e.g. "match_calls", "jobs_scored",
"persist_runs"). ``work_per_iteration`` is the amount of work one
iteration performs; throughput = sum(work) / sum(time).
"""

import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass, field

from bench.stats import LatencySummary, summarize_latencies, throughput_per_second

SECONDS_PER_MS = 1000.0


@dataclass(frozen=True)
class Benchmark:
    """One measurable unit of work."""

    name: str
    suite: str
    description: str
    fn: Callable[[], object]
    warmup: int = 1
    iterations: int = 30
    # Work units completed per iteration (comparisons, jobs, calls...).
    work_per_iteration: float = 1.0
    work_unit: str = "iterations"
    # Extra static context merged into the result (sizes, seeds...).
    config: dict = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    # Optional: run under tracemalloc to report peak Python allocations.
    measure_memory: bool = False


@dataclass(frozen=True)
class BenchmarkResult:
    benchmark: Benchmark
    latency: LatencySummary
    throughput: float
    throughput_unit: str
    peak_python_bytes: int | None

    def to_dict(self) -> dict:
        return {
            "name": self.benchmark.name,
            "suite": self.benchmark.suite,
            "description": self.benchmark.description,
            "config": self.benchmark.config,
            "warmup": self.benchmark.warmup,
            "iterations": self.benchmark.iterations,
            "work_per_iteration": self.benchmark.work_per_iteration,
            "work_unit": self.benchmark.work_unit,
            "latency_ms": self.latency.to_dict(),
            "throughput": self.throughput,
            "throughput_unit": self.throughput_unit,
            "peak_python_bytes": self.peak_python_bytes,
            "notes": list(self.benchmark.notes),
        }


def run_benchmark(bench: Benchmark) -> BenchmarkResult:
    """Run warmup + measured iterations; return the result record."""
    if bench.warmup < 0 or bench.iterations < 1:
        raise ValueError("warmup must be >= 0 and iterations >= 1")

    for _ in range(bench.warmup):
        bench.fn()

    samples_ms: list[float] = []
    tracing = bench.measure_memory
    peak = 0
    if tracing:
        tracemalloc.start()
    try:
        for _ in range(bench.iterations):
            start = time.perf_counter()
            bench.fn()
            elapsed_ms = (time.perf_counter() - start) * SECONDS_PER_MS
            samples_ms.append(elapsed_ms)
        if tracing:
            _, peak = tracemalloc.get_traced_memory()
    finally:
        if tracing:
            tracemalloc.stop()

    latency = summarize_latencies(samples_ms)
    total_work = bench.work_per_iteration * bench.iterations
    total_seconds = latency.total_ms / SECONDS_PER_MS
    throughput = throughput_per_second(total_work, total_seconds)
    return BenchmarkResult(
        benchmark=bench,
        latency=latency,
        throughput=throughput,
        throughput_unit=f"{bench.work_unit}/s",
        peak_python_bytes=peak if tracing else None,
    )


def skipped_result(name: str, suite: str, reason: str) -> dict:
    """Result record for a benchmark that could not run (infra missing)."""
    return {
        "name": name,
        "suite": suite,
        "status": "skipped",
        "reason": reason,
    }
