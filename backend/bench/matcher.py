"""Suite A — pure-Python v0 matcher micro-benchmarks.

Measures ``match()`` and its component functions with a
corpus-fitted ``TfidfVectorizer`` (the production scoring path — never
``UNIFORM_VECTORIZER``). Vectorizer fitting is timed separately; all
workload generation happens before any timed section.
"""

from collections.abc import Callable

from api.matching import (
    CandidateInput,
    JobInput,
    TfidfVectorizer,
    experience_match,
    keyword_overlap,
    match,
    skill_similarity,
)
from bench.runner import Benchmark
from bench.workloads import BATCH_SIZE_PRESETS, MATCHER_VARIANTS, generate_workload

# Iteration counts chosen so each benchmark stays in the seconds range;
# p99 requires >= 100 samples, so per-call benchmarks use >= 200.
MATCH_ALL_PAIRS_ITERATIONS = 25
MATCH_COMPONENT_ITERATIONS = 500
FIT_ITERATIONS = {10: 50, 100: 30, 1000: 10, 5000: 3}


def _spec_dict(spec) -> dict:
    return {
        "seed": spec.seed,
        "n_jobs": spec.n_jobs,
        "n_candidates": spec.n_candidates,
        "candidate_skill_range": list(spec.candidate_skill_range),
        "job_skill_range": list(spec.job_skill_range),
        "candidate_kw_range": list(spec.candidate_kw_range),
        "job_kw_range": list(spec.job_kw_range),
        "overlap_fraction": spec.overlap_fraction,
        "candidate_experience": spec.candidate_experience,
        "job_experience": spec.job_experience,
        "empty_job_skills_prob": spec.empty_job_skills_prob,
        "empty_job_kw_prob": spec.empty_job_kw_prob,
        "input_form": spec.input_form,
    }


def matcher_benchmarks() -> list[Benchmark]:
    """Build all suite-A benchmarks. Generation is untimed."""
    benches: list[Benchmark] = []

    for variant_name, spec in MATCHER_VARIANTS.items():
        workload = generate_workload(spec)
        candidate = workload.candidates[0]
        jobs = workload.jobs
        vectorizer = TfidfVectorizer.fit([list(j.skills) for _, j in jobs])
        comparisons = len(workload.candidates) * len(jobs)
        config = _spec_dict(spec)

        # Full-corpus pass through match() per iteration.
        def score_all(
            cand: CandidateInput = candidate,
            job_list=jobs,
            vec=vectorizer,
        ) -> None:
            for _, job_input in job_list:
                match(cand, job_input, vectorizer=vec)

        benches.append(
            Benchmark(
                name=f"matcher.match_all_pairs.{variant_name}",
                suite="matcher",
                description=(
                    "match() over every candidate/job pair in the "
                    "variant corpus (no sorting, no persistence)"
                ),
                fn=score_all,
                warmup=2,
                iterations=MATCH_ALL_PAIRS_ITERATIONS,
                work_per_iteration=comparisons,
                work_unit="comparisons",
                config=config,
                measure_memory=True,
            )
        )

        # Single-pair micro-latency on a representative mid-size pair.
        rep_job = jobs[len(jobs) // 2][1]

        def one_match(
            cand: CandidateInput = candidate,
            job_input: JobInput = rep_job,
            vec=vectorizer,
        ) -> object:
            return match(cand, job_input, vectorizer=vec)

        benches.append(
            Benchmark(
                name=f"matcher.match_single.{variant_name}",
                suite="matcher",
                description="one match() call on a representative pair",
                fn=one_match,
                warmup=10,
                iterations=300,
                work_per_iteration=1,
                work_unit="match_calls",
                config={**config, "pair": "candidate[0] x jobs[mid]"},
            )
        )

    # Component-level micro-benchmarks on the baseline variant.
    base = generate_workload(MATCHER_VARIANTS["baseline"])
    base_vec = TfidfVectorizer.fit([list(j.skills) for _, j in base.jobs])
    bc = base.candidates[0]
    bj = base.jobs[len(base.jobs) // 2][1]

    def bench_component(fn: Callable[..., object], *args: object) -> Benchmark:
        def call() -> object:
            return fn(*args)

        return Benchmark(
            name=f"matcher.component.{fn.__name__}",
            suite="matcher",
            description=f"{fn.__name__}() alone on a baseline pair",
            fn=call,
            warmup=10,
            iterations=MATCH_COMPONENT_ITERATIONS,
            work_per_iteration=1,
            work_unit="calls",
        )

    benches.append(bench_component(skill_similarity, bc.skills, bj.skills, base_vec))
    benches.append(
        bench_component(keyword_overlap, bc.domain_keywords, bj.domain_keywords)
    )
    benches.append(
        bench_component(
            experience_match,
            bc.total_experience_years,
            bj.experience_min_years,
            bj.experience_max_years,
        )
    )
    benches.append(
        Benchmark(
            name="matcher.vectorizer_transform_pair",
            suite="matcher",
            description="transform() for both sides of one pair",
            fn=lambda: (
                base_vec.transform(bc.skills),
                base_vec.transform(bj.skills),
            ),
            warmup=10,
            iterations=MATCH_COMPONENT_ITERATIONS,
            work_per_iteration=1,
            work_unit="transform_pairs",
        )
    )

    # Vectorizer fitting cost vs corpus size (documents = jobs).
    for size_name, preset in BATCH_SIZE_PRESETS.items():
        wl = generate_workload(preset)
        docs = [list(j.skills) for _, j in wl.jobs]
        n = len(docs)

        def fit_vec(documents=docs) -> TfidfVectorizer:
            return TfidfVectorizer.fit(documents)

        benches.append(
            Benchmark(
                name=f"matcher.vectorizer_fit.{size_name}",
                suite="matcher",
                description=(
                    "TfidfVectorizer.fit() over the job skill corpus "
                    "(IDF statistics only, no scoring)"
                ),
                fn=fit_vec,
                warmup=1,
                iterations=FIT_ITERATIONS.get(n, 3),
                work_per_iteration=n,
                work_unit="documents",
                config={"seed": preset.seed, "corpus_documents": n},
                notes=(
                    "fit(()) empty-corpus path not benchmarked; "
                    "production always fits a non-empty corpus or "
                    "explicitly handles the empty case",
                ),
            )
        )

    return benches
