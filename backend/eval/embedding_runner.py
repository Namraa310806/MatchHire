"""Embedding matcher v1 evaluation — Phase 4 Gate 8 experiment.

Runs the SAME golden dataset, SAME labels, and SAME metric definitions
as ``eval.runner`` (TF-IDF v0), changing ONLY the ``skill_similarity``
signal to mean-pooled sentence embeddings (``match_v1`` /
``SkillEmbeddingIndex``). Needs-review pairs are excluded through the
shared ``eligible_jobs_for`` helper, so both matchers rank identical
pools.

This is an experiment harness: it never modifies dataset labels, the
v0 matcher, or production code paths. The sentence-transformers model
loads lazily on first embed — a one-time ~90 MB HuggingFace download —
and only inside this entry point.

CLI::

    cd backend
    uv run python -m eval.embedding_runner --json report.json
"""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from api.matching import MatchResult
from api.matching.embeddings import (
    EmbeddingProvider,
    SkillEmbeddingIndex,
    get_default_provider,
    match_v1,
)
from api.matching.embeddings.sentence_transformers import model_load_seconds

from . import metrics
from .dataset import EvalCandidate, EvalDataset, EvalJob, load_dataset
from .runner import (
    DEFAULT_K,
    CandidateResult,
    RankedJob,
    eligible_jobs_for,
    evaluate_results,
    to_candidate_input,
    to_job_input,
)


def fit_embedding_index(
    jobs: Sequence[EvalJob], provider: EmbeddingProvider | None = None
) -> SkillEmbeddingIndex:
    """Build the embedding index over the job skill corpus.

    ``fit`` batch-encodes the union of canonical skill names — the
    experiment's in-memory analogue of ingestion-time job embeddings.
    """
    provider = provider or get_default_provider()
    return SkillEmbeddingIndex(provider).fit(job.skills for job in jobs)


def rank_jobs_for_candidate_v1(
    candidate: EvalCandidate,
    jobs,
    index: SkillEmbeddingIndex,
) -> tuple[RankedJob, ...]:
    """Rank one candidate with match_v1; identical ordering contract."""
    cand_input = to_candidate_input(candidate)
    scored = []
    for job in jobs:
        result: MatchResult = match_v1(cand_input, to_job_input(job), index=index)
        scored.append(
            RankedJob(
                job_id=job.job_id,
                total_score=result.total_score,
                skill_similarity=result.skill_similarity,
                experience_match=result.experience_match,
                keyword_overlap=result.keyword_overlap,
            )
        )
    scored.sort(key=lambda r: (-r.total_score, r.job_id))
    return tuple(scored)


def evaluate_candidate_v1(
    dataset: EvalDataset,
    candidate: EvalCandidate,
    index: SkillEmbeddingIndex,
    k: int = DEFAULT_K,
) -> CandidateResult:
    """Same contract as ``evaluate_candidate`` but with match_v1."""
    labels = {
        (label.candidate_id, label.job_id): label.relevance for label in dataset.labels
    }
    eligible_jobs, excluded = eligible_jobs_for(dataset, candidate)
    ranked = rank_jobs_for_candidate_v1(candidate, eligible_jobs, index)
    relevances = tuple(
        rel
        for r in ranked
        if (rel := labels[(candidate.candidate_id, r.job_id)]) is not None
    )

    return CandidateResult(
        candidate_id=candidate.candidate_id,
        ranked=ranked,
        relevances=relevances,
        needs_review_excluded=excluded,
        precision_at_5=metrics.precision_at_k(relevances, 5),
        precision_at_10=metrics.precision_at_k(relevances, min(k, 10)),
        ndcg_at_10=metrics.ndcg_at_k(relevances, k),
        reciprocal_rank=metrics.reciprocal_rank(relevances),
    )


def _report_from_results(
    dataset: EvalDataset,
    per_candidate: list[CandidateResult],
    k: int,
    extra: dict,
) -> dict:
    summary_rows = [
        {
            "candidate_id": r.candidate_id,
            "precision@5": r.precision_at_5,
            "precision@10": r.precision_at_10,
            "ndcg@10": r.ndcg_at_10,
            "reciprocal_rank": r.reciprocal_rank,
            "needs_review_excluded": r.needs_review_excluded,
        }
        for r in per_candidate
    ]
    top_rows = [
        {
            "candidate_id": r.candidate_id,
            "top10": [
                {
                    "job_id": rk.job_id,
                    "total_score": round(rk.total_score, 6),
                    "relevance": rel,
                }
                for rk, rel in zip(r.ranked[:10], r.relevances[:10], strict=True)
            ],
        }
        for r in per_candidate
    ]
    return {
        "dataset": {
            "candidates": len(dataset.candidates),
            "jobs": len(dataset.jobs),
            "labels": len(dataset.labels),
        },
        "k": k,
        "aggregate": metrics.aggregate(summary_rows),
        "per_candidate": summary_rows,
        "top10": top_rows,
        **extra,
    }


def evaluate_embedding_results(
    dataset: EvalDataset,
    provider: EmbeddingProvider | None = None,
    k: int = DEFAULT_K,
):
    """Per-candidate v1 results plus the fitted index."""
    index = fit_embedding_index(dataset.jobs, provider)
    return index, [
        evaluate_candidate_v1(dataset, c, index, k=k) for c in dataset.candidates
    ]


def evaluate_embedding(
    dataset: EvalDataset,
    provider: EmbeddingProvider | None = None,
    k: int = DEFAULT_K,
) -> dict:
    """Full v1 evaluation; JSON-serializable, same shape as evaluate()."""
    index, per_candidate = evaluate_embedding_results(dataset, provider, k=k)
    return _report_from_results(
        dataset,
        per_candidate,
        k,
        extra={
            "matcher": "embedding-v1",
            "skill_signal": "mean-pooled sentence embeddings, cosine",
            "model": index.model_name,
            "embedding_dimension": index.dimension,
            "fitted_skill_count": index.fitted_skill_count,
        },
    )


# ---------------------------------------------------------------------------
# Comparison report (v0 TF-IDF vs v1 embeddings, same pairs + labels)
# ---------------------------------------------------------------------------

_METRIC_KEYS = ("precision@5", "precision@10", "ndcg@10", "reciprocal_rank")
_EPS = 1e-9


def _rank_map(ranked) -> dict[str, int]:
    return {r.job_id: i for i, r in enumerate(ranked)}


def _rank_change_sort_key(change: dict) -> tuple[float, str]:
    delta = change["delta"]
    magnitude = abs(delta) if isinstance(delta, (int, float)) else 99
    return (-float(magnitude), str(change["job_id"]))


def _metric_row(result: CandidateResult) -> dict:
    return {
        "precision@5": result.precision_at_5,
        "precision@10": result.precision_at_10,
        "ndcg@10": result.ndcg_at_10,
        "reciprocal_rank": result.reciprocal_rank,
        "needs_review_excluded": result.needs_review_excluded,
    }


def compare_results(
    baseline_results: list[CandidateResult],
    experiment_results: list[CandidateResult],
    baseline_report: dict,
    experiment_report: dict,
) -> dict:
    """Diff v0 vs v1 per-candidate results over the FULL ranked pools.

    Both result lists must come from the same dataset version (same
    eligible pools — needs-review excluded identically). Rank changes
    compare positions across each candidate's complete ranking, not
    just the top-10.
    """
    exp_by_id = {r.candidate_id: r for r in experiment_results}
    per_candidate = []
    verdicts: dict[str, list[str]] = {
        "improved": [],
        "regressed": [],
        "tied": [],
    }
    for b in baseline_results:
        e = exp_by_id[b.candidate_id]
        b_metrics = _metric_row(b)
        e_metrics = _metric_row(e)
        metric_deltas = {
            key: {
                "tfidf": b_metrics[key],
                "embedding": e_metrics[key],
                "delta": (
                    e_metrics[key] - b_metrics[key]
                    if b_metrics[key] is not None and e_metrics[key] is not None
                    else None
                ),
            }
            for key in _METRIC_KEYS
        }
        b_pos = _rank_map(b.ranked)
        e_pos = _rank_map(e.ranked)
        rank_changes = []
        for jid in sorted(set(b_pos) | set(e_pos)):
            br, er = b_pos.get(jid), e_pos.get(jid)
            if br != er:
                rank_changes.append(
                    {
                        "job_id": jid,
                        "tfidf_rank": br,
                        "embedding_rank": er,
                        "delta": (
                            er - br if br is not None and er is not None else None
                        ),
                    }
                )
        rank_changes.sort(key=_rank_change_sort_key)
        deltas = [d["delta"] for d in metric_deltas.values() if d["delta"] is not None]
        total_delta = sum(deltas) if deltas else 0.0
        if total_delta > _EPS:
            verdict = "improved"
        elif total_delta < -_EPS:
            verdict = "regressed"
        else:
            verdict = "tied"
        verdicts[verdict].append(b.candidate_id)
        per_candidate.append(
            {
                "candidate_id": b.candidate_id,
                "verdict": verdict,
                "metric_deltas": metric_deltas,
                "rank_changes": rank_changes,
            }
        )

    agg_delta = {}
    for key in ("precision@5", "precision@10", "ndcg@10", "mrr"):
        bv = baseline_report["aggregate"].get(key)
        ev = experiment_report["aggregate"].get(key)
        agg_delta[key] = {
            "tfidf": bv,
            "embedding": ev,
            "delta": (ev - bv) if bv is not None and ev is not None else None,
        }

    return {
        "aggregate": {
            "tfidf": baseline_report["aggregate"],
            "embedding": experiment_report["aggregate"],
            "delta": agg_delta,
        },
        "per_candidate": per_candidate,
        "verdicts": verdicts,
    }


def run_comparison(dataset_dir: Path | str, k: int = DEFAULT_K) -> dict:
    """Run BOTH matchers on the same dataset and return full reports."""
    dataset = load_dataset(dataset_dir)
    _, base_results = evaluate_results(dataset, k=k)
    index, exp_results = evaluate_embedding_results(dataset, k=k)
    baseline = _report_from_results(dataset, base_results, k, {"matcher": "tfidf-v0"})
    experiment = _report_from_results(
        dataset,
        exp_results,
        k,
        {
            "matcher": "embedding-v1",
            "skill_signal": "mean-pooled sentence embeddings, cosine",
            "model": index.model_name,
            "embedding_dimension": index.dimension,
            "fitted_skill_count": index.fitted_skill_count,
        },
    )
    return {
        "baseline": baseline,
        "experiment": experiment,
        "comparison": compare_results(base_results, exp_results, baseline, experiment),
        "model_load_seconds": model_load_seconds(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="MatchHire Gate-8 embedding matcher evaluation"
    )
    parser.add_argument(
        "--dataset",
        default=str(Path(__file__).parent),
        help="Directory containing candidates/jobs/labels CSVs",
    )
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    parser.add_argument("--json", action="store_true", help="Emit full JSON report")
    parser.add_argument(
        "--experiment-only",
        action="store_true",
        help="Run only the embedding matcher (no TF-IDF comparison)",
    )
    args = parser.parse_args()

    dataset = load_dataset(args.dataset)
    if args.experiment_only:
        report = evaluate_embedding(dataset, k=args.k)
        print(json.dumps(report, indent=2) if args.json else _summary(report))
        return

    result = run_comparison(args.dataset, k=args.k)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    _print_comparison(result)


def _summary(report: dict) -> str:
    agg = report["aggregate"]
    return (
        f"Embedding v1: P@5={agg['precision@5']:.4f} "
        f"P@10={agg['precision@10']:.4f} "
        f"nDCG@10={agg['ndcg@10'] if agg['ndcg@10'] is not None else 'n/a'} "
        f"MRR={agg['mrr']:.4f} (model={report.get('model')})"
    )


def _print_comparison(result: dict) -> None:
    cmp_ = result["comparison"]
    agg = cmp_["aggregate"]
    print("=== Gate 8: TF-IDF (v0) vs Embedding (v1) ===")
    print(
        f"Model: {result['experiment'].get('model')} "
        f"(dim={result['experiment'].get('embedding_dimension')}, "
        f"load={result.get('model_load_seconds')})"
    )
    for key in ("precision@5", "precision@10", "ndcg@10", "mrr"):
        d = agg["delta"][key]
        print(
            f"  {key:<14} tfidf={d['tfidf']:.4f} "
            f"emb={d['embedding']:.4f} delta={d['delta']:+.4f}"
        )
    print("Verdicts:", dict(cmp_["verdicts"].items()))
    for pc in cmp_["per_candidate"]:
        md = pc["metric_deltas"]
        print(
            f"  {pc['candidate_id']:<24} {pc['verdict']:<9} "
            f"dP@5={md['precision@5']['delta']:+.2f} "
            f"dP@10={md['precision@10']['delta']:+.2f} "
            f"dnDCG={md['ndcg@10']['delta'] if md['ndcg@10']['delta'] is not None else 'n/a'} "
            f"dMRR={md['reciprocal_rank']['delta']:+.2f}"
        )


if __name__ == "__main__":
    main()
