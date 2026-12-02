"""Tests for the Gate-6 benchmark harness itself.

These verify harness correctness — deterministic generation, stable
sizes, stats math, output schema, and edge cases — NOT matcher
performance. They run under the test settings (SQLite/locmem) and must
not touch PostgreSQL or Redis.
"""

import json

import pytest

from bench import workloads
from bench.runner import Benchmark, run_benchmark, skipped_result
from bench.stats import (
    MIN_SAMPLES_P95,
    MIN_SAMPLES_P99,
    percentile_nearest_rank,
    summarize_latencies,
    throughput_per_second,
)


class TestPercentiles:
    def test_nearest_rank_basic(self):
        samples = list(range(1, 101))  # 1..100
        assert percentile_nearest_rank(samples, 50) == 50
        assert percentile_nearest_rank(samples, 95) == 95
        assert percentile_nearest_rank(samples, 99) == 99
        assert percentile_nearest_rank(samples, 100) == 100
        assert percentile_nearest_rank(samples, 0) == 1

    def test_nearest_rank_small(self):
        assert percentile_nearest_rank([5.0], 50) == 5.0
        assert percentile_nearest_rank([1.0, 2.0, 3.0, 4.0], 95) == 4.0

    def test_empty_raises(self):
        with pytest.raises(ValueError):
            percentile_nearest_rank([], 50)

    def test_out_of_range_raises(self):
        with pytest.raises(ValueError):
            percentile_nearest_rank([1.0], 101)


class TestSummarize:
    def test_summary_fields(self):
        summary = summarize_latencies([1.0, 2.0, 3.0, 4.0, 5.0])
        assert summary.count == 5
        assert summary.min_ms == 1.0
        assert summary.max_ms == 5.0
        assert summary.mean_ms == pytest.approx(3.0)
        assert summary.total_ms == pytest.approx(15.0)
        assert summary.p50_ms == 3.0

    def test_p95_gated_below_20_samples(self):
        summary = summarize_latencies([1.0] * (MIN_SAMPLES_P95 - 1))
        assert summary.p95_ms is None
        assert summary.p99_ms is None

    def test_p95_present_at_threshold(self):
        summary = summarize_latencies([1.0] * MIN_SAMPLES_P95)
        assert summary.p95_ms == 1.0
        assert summary.p99_ms is None

    def test_p99_gated_below_100_samples(self):
        summary = summarize_latencies([1.0] * (MIN_SAMPLES_P99 - 1))
        assert summary.p99_ms is None

    def test_p99_present_at_threshold(self):
        summary = summarize_latencies([1.0] * MIN_SAMPLES_P99)
        assert summary.p99_ms == 1.0

    def test_empty_raises(self):
        with pytest.raises(ValueError):
            summarize_latencies([])


class TestThroughput:
    def test_basic(self):
        assert throughput_per_second(100.0, 2.0) == 50.0

    def test_zero_duration_raises(self):
        with pytest.raises(ValueError):
            throughput_per_second(10.0, 0.0)


class TestRunBenchmark:
    def test_warmup_excluded(self):
        calls = {"n": 0}

        def fn():
            calls["n"] += 1

        bench = Benchmark(
            name="t",
            suite="test",
            description="d",
            fn=fn,
            warmup=3,
            iterations=5,
            work_per_iteration=2,
            work_unit="units",
        )
        result = run_benchmark(bench)
        assert calls["n"] == 8  # 3 warmup + 5 measured
        assert result.latency.count == 5
        assert result.throughput_unit == "units/s"
        # throughput = total work / total measured seconds; just check > 0
        assert result.throughput > 0

    def test_result_dict_schema(self):
        bench = Benchmark(
            name="t2",
            suite="test",
            description="d",
            fn=lambda: None,
            warmup=0,
            iterations=25,
        )
        data = run_benchmark(bench).to_dict()
        for key in (
            "name",
            "suite",
            "description",
            "config",
            "warmup",
            "iterations",
            "work_per_iteration",
            "work_unit",
            "latency_ms",
            "throughput",
            "throughput_unit",
            "peak_python_bytes",
            "notes",
        ):
            assert key in data
        lat = data["latency_ms"]
        for key in (
            "count",
            "min_ms",
            "max_ms",
            "mean_ms",
            "p50_ms",
            "p95_ms",
            "p99_ms",
            "total_ms",
        ):
            assert key in lat
        # 25 samples -> p95 present, p99 absent
        assert lat["p95_ms"] is not None
        assert lat["p99_ms"] is None
        json.dumps(data)  # must be JSON-serializable

    def test_invalid_counts_raise(self):
        bench = Benchmark(
            name="t3",
            suite="test",
            description="d",
            fn=lambda: None,
            warmup=-1,
            iterations=0,
        )
        with pytest.raises(ValueError):
            run_benchmark(bench)

    def test_memory_measurement(self):
        bench = Benchmark(
            name="t4",
            suite="test",
            description="d",
            fn=lambda: [0] * 1000,
            warmup=0,
            iterations=2,
            measure_memory=True,
        )
        result = run_benchmark(bench)
        assert result.peak_python_bytes is not None
        assert result.peak_python_bytes > 0

    def test_skipped_result_shape(self):
        rec = skipped_result("x", "db", "no postgres")
        assert rec["status"] == "skipped"
        assert rec["reason"] == "no postgres"
        json.dumps(rec)


class TestWorkloadDeterminism:
    def test_same_seed_same_workload(self):
        spec = workloads.size_spec("det", 25, seed=12345)
        w1 = workloads.generate_workload(spec)
        w2 = workloads.generate_workload(spec)
        assert w1.candidates == w2.candidates
        assert w1.jobs == w2.jobs
        assert w1.total_comparisons == 25

    def test_different_seed_differs(self):
        s1 = workloads.WorkloadSpec(name="a", seed=1, n_jobs=20)
        s2 = workloads.WorkloadSpec(name="b", seed=2, n_jobs=20)
        w1 = workloads.generate_workload(s1)
        w2 = workloads.generate_workload(s2)
        assert w1.jobs != w2.jobs

    def test_stable_sizes(self):
        for name, spec in workloads.BATCH_SIZE_PRESETS.items():
            w = workloads.generate_workload(spec)
            expected = {"small": 10, "medium": 100, "large": 1000, "stress": 5000}[name]
            assert len(w.jobs) == expected
            assert len(w.candidates) == spec.n_candidates

    def test_job_ids_deterministic(self):
        w = workloads.generate_workload(workloads.size_spec("ids", 15))
        assert [jid for jid, _ in w.jobs] == list(range(1, 16))

    def test_inputs_are_matcher_types(self):
        from api.matching import CandidateInput, JobInput

        w = workloads.generate_workload(workloads.size_spec("types", 5))
        assert all(isinstance(c, CandidateInput) for c in w.candidates)
        assert all(isinstance(j, JobInput) for _, j in w.jobs)

    def test_empty_variant_actually_empty(self):
        spec = workloads.size_spec(
            "empty",
            30,
            empty_job_skills_prob=1.0,
            empty_job_kw_prob=1.0,
        )
        w = workloads.generate_workload(spec)
        empty_skill_jobs = [j for _, j in w.jobs if not j.skills]
        # ~all jobs empty; allow rng edge: at least half must be empty
        assert len(empty_skill_jobs) >= 15

    def test_alias_variant_uses_aliases(self):
        spec = workloads.size_spec(
            "alias",
            30,
            input_form="alias",
            candidate_skill_range=(5, 8),
            job_skill_range=(5, 8),
        )
        w = workloads.generate_workload(spec)
        canonical = set(workloads.skill_pool())
        alias_terms = [t for _, j in w.jobs for t in j.skills if t not in canonical]
        assert alias_terms, "alias variant produced no alias terms"

    def test_vocab_terms_only(self):
        """Generated terms must come from the real vocabularies."""
        w = workloads.generate_workload(workloads.size_spec("vocab", 30))
        skill_vocab = set(workloads.skill_pool())
        kw_vocab = set(workloads.keyword_pool())
        for _, j in w.jobs:
            assert set(j.skills) <= skill_vocab
            assert set(j.domain_keywords) <= kw_vocab

    def test_matcher_variants_all_generate(self):
        for name, spec in workloads.MATCHER_VARIANTS.items():
            w = workloads.generate_workload(spec)
            assert len(w.jobs) == spec.n_jobs, name
            assert len(w.candidates) == spec.n_candidates, name
