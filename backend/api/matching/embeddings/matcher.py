"""v1 experimental matcher — embedding skill similarity, same 3-signal formula.

``match_v1`` is identical to the Gate-1 ``match()`` EXCEPT the
``skill_similarity`` signal: instead of TF-IDF cosine it uses cosine
over mean-pooled canonical-skill embeddings (``SkillEmbeddingIndex``).
Experience and keyword components are the same functions with the
same SPEC weights — only the skill signal changes (playbook Gate 8).

Experimental score formula (NOT claimed calibrated or comparable to
v0 totals)::

    total = 0.50 * emb_skill_sim + 0.30 * experience_match
          + 0.20 * keyword_overlap

``emb_skill_sim`` is cosine in [-1, 1]; it is clamped to [0, 1] before
weighting so the result contract (``MatchResult`` bounds) holds —
documented in docs/EMBEDDING_EXPERIMENT.md.

Everything here is pure Python + the injected index/provider: no
Django, no I/O, no model loading (the provider owns that lazily).
"""

from api.matching.batch import ScoredJob
from api.matching.config import DEFAULT_CONFIG, MatchConfig
from api.matching.embeddings.skills import SkillEmbeddingIndex
from api.matching.engine import MatchResult
from api.matching.experience import experience_match
from api.matching.inputs import CandidateInput, JobInput
from api.matching.keywords import keyword_overlap


def embedding_skill_similarity(
    candidate_skills,
    job_skills,
    index: SkillEmbeddingIndex,
) -> float:
    """Clamped cosine similarity of pooled skill embeddings, in [0, 1]."""
    raw = index.similarity(candidate_skills, job_skills)
    return min(max(raw, 0.0), 1.0)


def match_v1(
    candidate: CandidateInput,
    job: JobInput,
    *,
    index: SkillEmbeddingIndex,
    config: MatchConfig = DEFAULT_CONFIG,
) -> MatchResult:
    """Score one pair with the v1 (embedding) skill signal.

    Same contract as ``match()``: returns a ``MatchResult`` with all
    components in [0, 1]; raises on non-finite/out-of-range internals.
    """
    sim = embedding_skill_similarity(candidate.skills, job.skills, index)
    exp = experience_match(
        candidate.total_experience_years,
        job.experience_min_years,
        job.experience_max_years,
    )
    kw = keyword_overlap(candidate.domain_keywords, job.domain_keywords)

    total = (
        config.skill_weight * sim
        + config.experience_weight * exp
        + config.keyword_weight * kw
    )
    total = min(max(total, 0.0), 1.0)

    return MatchResult(
        total_score=total,
        skill_similarity=sim,
        experience_match=exp,
        keyword_overlap=kw,
    )


def score_batch_v1(
    candidate: CandidateInput,
    jobs,
    index: SkillEmbeddingIndex,
    config: MatchConfig = DEFAULT_CONFIG,
):
    """Score ``candidate`` against ``(job_id, JobInput)`` pairs with v1.

    Returns the same ``ScoredJob`` list and the same deterministic
    ordering as ``score_batch`` (total desc, job_id asc). ``index``
    should be ``fit()`` over the job corpus first so embedding happens
    in one batch rather than per pair.
    """
    scored = [
        ScoredJob(
            job_id=job_id,
            result=match_v1(candidate, job_input, index=index, config=config),
        )
        for job_id, job_input in jobs
    ]
    scored.sort(key=lambda s: (-s.result.total_score, s.job_id))
    return scored
