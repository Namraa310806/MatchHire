"""Suite B — in-memory batch scoring benchmarks.

Times ``score_batch`` (and the vectorizer fit that precedes it) over
increasing corpus sizes, plus candidate-count scaling and sparse/empty
inputs. The golden evaluation dataset is included as a realistic
reference workload — its labels are never read or modified.
"""

from api.matching import TfidfVectorizer, score_batch
from bench.runner import Benchmark
from bench.workloads import (
    BATCH_SIZE_PRESETS,
    WorkloadSpec,
    generate_workload,
)

# Iterations tuned per size so wall-clock stays reasonable while p99
# remains meaningful where the sample count allows (>= 100 needed).
BATCH_ITERATIONS = {10: 200, 100: 100, 1000: 30, 5000: 8}
FIT_ITERATIONS = {10: 50, 100: 30, 1000: 10, 5000: 3}

# Candidate-count scaling presets (single shared vectorizer per run,
# exactly like production).
CANDIDATE_SCALING: dict[str, WorkloadSpec] = {
    "cand5_x_100jobs": WorkloadSpec(
        name="cand5_x_100jobs",
        seed=20261202,
        n_jobs=100,
        n_candidates=5,
    ),
    "cand5_x_1000jobs": WorkloadSpec(
        name="cand5_x_1000jobs",
        seed=20261202,
        n_jobs=1000,
        n_candidates=5,
    ),
    "cand1_x_1000jobs_dense": WorkloadSpec(
        name="cand1_x_1000jobs_dense",
        seed=20261203,
        n_jobs=1000,
        n_candidates=1,
        overlap_fraction=0.8,
        candidate_skill_range=(10, 18),
        job_skill_range=(10, 18),
    ),
    "cand1_x_1000jobs_sparse": WorkloadSpec(
        name="cand1_x_1000jobs_sparse",
        seed=20261204,
        n_jobs=1000,
        n_candidates=1,
        overlap_fraction=0.0,
        empty_job_skills_prob=0.3,
        empty_job_kw_prob=0.3,
        candidate_skill_range=(2, 5),
        job_skill_range=(2, 8),
    ),
}


def _fit_docs(workload) -> list[list[str]]:
    return [list(j.skills) for _, j in workload.jobs]


def batch_benchmarks() -> list[Benchmark]:
    benches: list[Benchmark] = []

    for size_name, preset in BATCH_SIZE_PRESETS.items():
        workload = generate_workload(preset)
        docs = _fit_docs(workload)
        vectorizer = TfidfVectorizer.fit(docs)
        candidate = workload.candidates[0]
        jobs = list(workload.jobs)
        n = len(jobs)
        iters = BATCH_ITERATIONS.get(n, 10)

        def score(vec=vectorizer, cand=candidate, job_list=jobs):
            return score_batch(cand, job_list, vec)

        benches.append(
            Benchmark(
                name=f"batch.score_batch.{size_name}",
                suite="batch",
                description=(
                    "score_batch: one candidate x all jobs with a "
                    "pre-fitted shared vectorizer, incl. ranking sort"
                ),
                fn=score,
                warmup=2,
                iterations=iters,
                work_per_iteration=n,
                work_unit="jobs_scored",
                config={
                    "seed": preset.seed,
                    "n_jobs": n,
                    "n_candidates": len(workload.candidates),
                    "vectorizer": "corpus-fitted",
                },
                measure_memory=n >= 1000,
            )
        )

        def fit(documents=docs):
            return TfidfVectorizer.fit(documents)

        benches.append(
            Benchmark(
                name=f"batch.vectorizer_fit.{size_name}",
                suite="batch",
                description="TfidfVectorizer.fit over job skill corpus",
                fn=fit,
                warmup=1,
                iterations=FIT_ITERATIONS.get(n, 3),
                work_per_iteration=n,
                work_unit="documents",
                config={"seed": preset.seed, "corpus_documents": n},
            )
        )

    # Candidate-count scaling: C candidates x J jobs per iteration.
    for cname, spec in CANDIDATE_SCALING.items():
        workload = generate_workload(spec)
        vectorizer = TfidfVectorizer.fit(_fit_docs(workload))
        jobs = list(workload.jobs)
        cands = list(workload.candidates)
        comparisons = len(cands) * len(jobs)

        def score_multi(vec=vectorizer, candidates=cands, job_list=jobs):
            for cand in candidates:
                score_batch(cand, job_list, vec)

        benches.append(
            Benchmark(
                name=f"batch.candidate_scaling.{cname}",
                suite="batch",
                description=(
                    "score_batch once per candidate over the full job "
                    "list (shared vectorizer, as production does)"
                ),
                fn=score_multi,
                warmup=2,
                iterations=15 if len(jobs) <= 100 else 5,
                work_per_iteration=comparisons,
                work_unit="comparisons",
                config={
                    "seed": spec.seed,
                    "n_jobs": len(jobs),
                    "n_candidates": len(cands),
                },
                measure_memory=True,
            )
        )

    # Empty-input edge cases.
    empty_spec = WorkloadSpec(
        name="batch_empty",
        seed=20261205,
        n_jobs=200,
        n_candidates=1,
        candidate_skill_range=(0, 0),
        job_skill_range=(0, 0),
        candidate_kw_range=(0, 0),
        job_kw_range=(0, 0),
        job_experience="none",
        candidate_experience="known",
    )
    empty_wl = generate_workload(empty_spec)
    empty_vec = TfidfVectorizer.fit(_fit_docs(empty_wl))
    empty_jobs = list(empty_wl.jobs)

    def score_empty(vec=empty_vec, cand=empty_wl.candidates[0], job_list=empty_jobs):
        return score_batch(cand, job_list, vec)

    benches.append(
        Benchmark(
            name="batch.score_batch.empty_inputs",
            suite="batch",
            description=(
                "score_batch with all-empty skills/keywords and no "
                "experience requirements (degenerate floor case)"
            ),
            fn=score_empty,
            warmup=2,
            iterations=100,
            work_per_iteration=len(empty_jobs),
            work_unit="jobs_scored",
            config={"n_jobs": len(empty_jobs), "all_inputs_empty": True},
        )
    )

    return benches


def eval_benchmarks() -> list[Benchmark]:
    """Golden evaluation dataset as a realistic reference workload."""
    from pathlib import Path

    from eval import runner as eval_runner
    from eval.dataset import load_dataset

    dataset = load_dataset(Path(__file__).resolve().parent.parent / "eval")
    vectorizer = eval_runner.fit_job_corpus_vectorizer(dataset.jobs)
    n_pairs = len(dataset.candidates) * len(dataset.jobs)

    def run_eval() -> dict:
        return eval_runner.evaluate(dataset, vectorizer=vectorizer)

    return [
        Benchmark(
            name="eval.full_evaluate",
            suite="eval",
            description=(
                "eval.runner.evaluate: rank + metric computation over "
                "the golden dataset (10 candidates x 60 jobs); labels "
                "are read for metrics but never modified"
            ),
            fn=run_eval,
            warmup=2,
            iterations=20,
            work_per_iteration=n_pairs,
            work_unit="comparisons",
            config={
                "candidates": len(dataset.candidates),
                "jobs": len(dataset.jobs),
                "labels": len(dataset.labels),
                "vectorizer": "corpus-fitted",
            },
            notes=(
                "Includes metric computation (P@k, nDCG, MRR), not "
                "pure scoring — a superset of the batch path",
            ),
        )
    ]
