"""Batch scoring over the v0 matching engine — pure Python, no Django.

``score_batch`` scores one ``CandidateInput`` against a collection of
``JobInput`` values using a SINGLE shared ``TfidfVectorizer``, so every
pair in a batch sees identical IDF weights. Each result is produced by
the unmodified Gate 1 ``match()`` — batch scoring adds no new formula,
it only amortizes vectorizer sharing and result ordering.

Equivalence guarantee: for identical inputs and the same vectorizer,
``score_batch`` returns exactly the ``MatchResult`` that ``match()``
returns per pair (verified by tests).
"""

from collections.abc import Sequence
from dataclasses import dataclass

from api.matching.config import DEFAULT_CONFIG, MatchConfig
from api.matching.engine import MatchResult, match
from api.matching.inputs import CandidateInput, JobInput
from api.matching.tfidf import TfidfVectorizer


@dataclass(frozen=True)
class ScoredJob:
    """One job's match result plus its caller-supplied identifier."""

    job_id: int
    result: MatchResult


def score_batch(
    candidate: CandidateInput,
    jobs: Sequence[tuple[int, JobInput]],
    vectorizer: TfidfVectorizer,
    config: MatchConfig = DEFAULT_CONFIG,
) -> list[ScoredJob]:
    """Score ``candidate`` against ``jobs`` with one shared vectorizer.

    Args:
        candidate: Candidate skills/experience/keywords.
        jobs: ``(job_id, JobInput)`` pairs; ``job_id`` is an opaque
            caller identifier echoed back in the result.
        vectorizer: REQUIRED shared vectorizer for the whole batch —
            fitted once over the job corpus by the caller. There is no
            default: production paths must not silently use uniform
            weights (same contract as ``match()``).
        config: Scoring weights (SPEC 50/30/20 by default).

    Returns:
        ``ScoredJob`` list in deterministic order: ``total_score``
        descending, ties broken by ``job_id`` ascending. Empty ``jobs``
        returns ``[]``.
    """
    scored = [
        ScoredJob(
            job_id=job_id,
            result=match(candidate, job_input, config=config, vectorizer=vectorizer),
        )
        for job_id, job_input in jobs
    ]
    scored.sort(key=lambda s: (-s.result.total_score, s.job_id))
    return scored
