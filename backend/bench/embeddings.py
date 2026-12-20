"""Suite E — embedding matcher v1 benchmarks (Gate 8 experiment).

Measures the REAL sentence-transformers provider
(``sentence-transformers/all-MiniLM-L6-v2``, CPU) end to end:

- ``model_load`` — cold model construction (weights already in the HF
  cache; a first-ever run additionally pays the ~90 MB download).
- ``encode_skill_texts`` — batched encoding of canonical skill names.
- ``index_build`` — ``SkillEmbeddingIndex.fit`` + per-job pooled
  vectors: the experiment's analogue of ingestion-time job embedding
  precomputation (in memory only, nothing persisted).
- ``score_batch_v1`` — candidate vs all jobs with precomputed index:
  cosine + experience + keyword + weighted total + deterministic sort.
- ``cosine_pair`` — raw 384-dim cosine micro-latency.
- ``full_eval`` — ``eval.embedding_runner.evaluate_embedding`` on the
  golden dataset (600 pairs + metrics).

Workloads use the same deterministic generator as the other suites at
2,000 and 20,000 jobs (playbook-required sizes). All randomness is
seeded; model weights are fixed; results are deterministic modulo
BLAS/thread scheduling noise.
"""

from api.matching import CandidateInput
from api.matching.embeddings import (
    SkillEmbeddingIndex,
    cosine_similarity,
    score_batch_v1,
)
from api.matching.embeddings import sentence_transformers as st_provider
from api.matching.embeddings.sentence_transformers import (
    get_default_provider,
)
from bench.runner import Benchmark
from bench.workloads import GeneratedWorkload, WorkloadSpec, generate_workload

SEED_BASE = 20261212

# (name, n_jobs, iterations) — embedding passes are heavier than the
# pure-Python matcher, so iteration counts are smaller.
EMBEDDING_SIZES = {
    "2k": (2000, 5),
    "20k": (20000, 3),
}


def _spec(name: str, n_jobs: int) -> WorkloadSpec:
    return WorkloadSpec(
        name=name,
        seed=SEED_BASE,
        n_jobs=n_jobs,
        candidate_skill_range=(3, 8),
        job_skill_range=(3, 10),
    )


def _index_for(workload: GeneratedWorkload, provider) -> SkillEmbeddingIndex:
    """Pre-fit index (untimed setup) — mirrors stored job embeddings."""
    return SkillEmbeddingIndex(provider).fit(
        job_input.skills for _, job_input in workload.jobs
    )


def _pooled_vectors(index: SkillEmbeddingIndex, workload) -> dict:
    """job_id -> pooled vector, precomputed (untimed)."""
    return {
        job_id: index.vector_for(job_input.skills)
        for job_id, job_input in workload.jobs
    }


def embeddings_benchmarks() -> list[Benchmark]:
    """Build all suite-E benchmarks. Model load happens in warmup."""
    provider = get_default_provider()
    benches: list[Benchmark] = []

    # Warm the model once BEFORE building timed sections so per-benchmark
    # warmups measure steady-state, not first-load. Load time itself is
    # measured separately by embeddings.model_load below.
    _ = provider.dimension
    load_seconds = st_provider.model_load_seconds()

    # -- encode_skill_texts: raw provider throughput ---------------------
    from bench.workloads import skill_pool

    skill_texts = list(skill_pool())  # all ~587 canonical names

    def encode_all(texts=skill_texts) -> None:
        provider.embed_texts(texts)

    benches.append(
        Benchmark(
            name="embeddings.encode_skill_texts.corpus",
            suite="embeddings",
            description=(
                "embed_texts() over every canonical skill name in the "
                "fixed vocabulary (single batched call)"
            ),
            fn=encode_all,
            warmup=2,
            iterations=10,
            work_per_iteration=len(skill_texts),
            work_unit="texts",
            config={
                "model": provider.model_name,
                "unique_skill_texts": len(skill_texts),
                "model_load_seconds_excluded": load_seconds,
            },
            measure_memory=True,
        )
    )

    # -- cosine_pair micro ------------------------------------------------
    probe_index = SkillEmbeddingIndex(provider)
    vec_a = probe_index.vector_for(("Python", "Django", "PostgreSQL"))
    vec_b = probe_index.vector_for(("React", "JavaScript", "Node.js"))

    def one_cosine() -> float:
        return cosine_similarity(vec_a, vec_b)

    benches.append(
        Benchmark(
            name="embeddings.cosine_pair",
            suite="embeddings",
            description="cosine_similarity() on two 384-dim pooled vectors",
            fn=one_cosine,
            warmup=10,
            iterations=500,
            work_per_iteration=1,
            work_unit="cosine_calls",
            config={"dimension": len(vec_a)},
        )
    )

    # -- per-size: index build + batch scoring ----------------------------
    for size_name, (n_jobs, iterations) in EMBEDDING_SIZES.items():
        workload = generate_workload(_spec(f"emb_{size_name}", n_jobs))
        candidate = workload.candidates[0]
        config = {
            "seed": workload.spec.seed,
            "n_jobs": n_jobs,
            "model": provider.model_name,
            "model_load_seconds_excluded": load_seconds,
        }

        # index_build: fresh index each iteration — embed union of
        # canonical skills + pool every job's vector (precompute path).
        def build_index(wl=workload) -> SkillEmbeddingIndex:
            idx = SkillEmbeddingIndex(provider)
            idx.fit(job_input.skills for _, job_input in wl.jobs)
            for _, job_input in wl.jobs:
                idx.vector_for(job_input.skills)
            return idx

        benches.append(
            Benchmark(
                name=f"embeddings.index_build.{size_name}",
                suite="embeddings",
                description=(
                    "fresh SkillEmbeddingIndex: batch-embed unique "
                    "canonical skills + mean-pool/normalize every job "
                    "(analogue of ingestion-time embedding precompute)"
                ),
                fn=build_index,
                warmup=1,
                iterations=iterations,
                work_per_iteration=n_jobs,
                work_unit="jobs_embedded",
                config=config,
                measure_memory=True,
            )
        )

        # score_batch_v1 with a PREBUILT index (steady-state: job set
        # vectors cached — the "stored embeddings" scoring path).
        index = _index_for(workload, provider)
        _pooled_vectors(index, workload)  # warm set-vector cache
        pairs = [(jid, ji) for jid, ji in workload.jobs]

        def score_all(
            cand: CandidateInput = candidate,
            job_pairs=pairs,
            idx=index,
        ) -> None:
            score_batch_v1(cand, job_pairs, idx)

        benches.append(
            Benchmark(
                name=f"embeddings.score_batch_v1.{size_name}",
                suite="embeddings",
                description=(
                    "score_batch_v1: cosine + experience + keyword + "
                    "weighted total + sort over precomputed job vectors"
                ),
                fn=score_all,
                warmup=2,
                iterations=iterations * 2,
                work_per_iteration=n_jobs,
                work_unit="jobs_scored",
                config=config,
                measure_memory=True,
            )
        )

    # -- full golden-dataset evaluation -----------------------------------
    from pathlib import Path

    from eval.dataset import load_dataset
    from eval.embedding_runner import evaluate_embedding_results

    dataset = load_dataset(Path(__file__).resolve().parent.parent / "eval")

    def full_eval() -> None:
        evaluate_embedding_results(dataset)

    benches.append(
        Benchmark(
            name="embeddings.full_eval.golden",
            suite="embeddings",
            description=(
                "evaluate_embedding_results on the golden dataset "
                "(10 candidates x 60 jobs, includes index fit)"
            ),
            fn=full_eval,
            warmup=1,
            iterations=5,
            work_per_iteration=600,
            work_unit="pairs_scored",
            config={
                "model": provider.model_name,
                "model_load_seconds_excluded": load_seconds,
            },
            measure_memory=True,
        )
    )

    # -- model_load LAST: resets the shared cache, then times cold loads --
    model_name = provider.model_name

    def cold_load() -> None:
        st_provider.reset_model_cache()
        st_provider.load_model(model_name)

    benches.append(
        Benchmark(
            name="embeddings.model_load",
            suite="embeddings",
            description=(
                "cold SentenceTransformer construction on CPU "
                "(weights cached in HF cache; first-ever download "
                "excluded only if previously fetched)"
            ),
            fn=cold_load,
            warmup=0,
            iterations=3,
            work_per_iteration=1,
            work_unit="model_loads",
            config={"model": model_name},
            notes=(
                "each iteration reloads the model from the local HF "
                "cache; includes safetensors weight load + graph init, "
                "excludes any network download after first fetch",
            ),
        )
    )

    return benches
