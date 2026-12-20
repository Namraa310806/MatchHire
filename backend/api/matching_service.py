"""Django-facing matching service (Phase 4 Gate 4).

Bridges the pure-Python v0 engine (``api.matching`` — no Django
imports) to the ORM: builds ``CandidateInput``/``JobInput`` from
persisted rows, fits the shared corpus vectorizer, batch-scores, and
persists ``MatchScore`` rows idempotently.

Eligibility (SPEC): only ``is_active=True`` jobs are scored — inactive
jobs are excluded. Candidate must have a ``CandidateProfile``;
missing experience stays ``None`` (unknown), never coerced to 0.

Vectorizer: fitted once per scoring run over the eligible job corpus
(``TfidfVectorizer.fit`` on each job's canonical skill names, jobs
ordered by id for determinism). One vectorizer instance is shared by
the entire batch — never ``UNIFORM_VECTORIZER`` in this path, and
never refit per candidate. An empty corpus yields ``fit(())`` —
uniform weights, explicitly unfitted (documented limitation).

Persistence: ``MatchScore`` unique (candidate, job); upsert via
``bulk_create(update_conflicts=True)`` inside one transaction.
``base_score`` = organic total (untouched by sponsorship);
``final_score`` = ``base_score`` + approved sponsored boost, capped
at 1.0 (Gate 7 — see ``api.sponsorship``). Component scores stored
separately per schema.

Skill signal (Gate 8 experiment): ``MATCHER_SKILL_SIGNAL`` selects the
skill-similarity implementation — ``"tfidf"`` (default, v0) or
``"embedding"`` (v1, mean-pooled sentence embeddings computed in memory
per run; nothing persisted). Only the skill signal changes; formula,
persistence, caching, and sponsorship are identical.

Stale-task protection: candidate inputs (profile.updated_at,
experience, keywords, skill names) plus the eligible job-id set are
fingerprinted before scoring and re-verified inside the same
transaction under ``select_for_update`` on the profile row. If inputs
changed mid-run the batch aborts without writing — a newer execution
produces the fresh scores. Overlapping executions serialize on the
profile row lock; the second recomputes current state, so writes are
always of the latest inputs (idempotent upsert makes duplicates
harmless).
"""

import hashlib
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from api import cache_service, sponsorship
from api.matching import (
    CandidateInput,
    JobInput,
    TfidfVectorizer,
    score_batch,
)
from api.matching.batch import ScoredJob
from api.models import CandidateProfile, CandidateSkill, Job, JobSkill, MatchScore

_SCORE_QUANTUM = Decimal("0.0001")


def _dec(value) -> float | None:
    return float(value) if value is not None else None


def _candidate_skill_names(profile: CandidateProfile) -> list[str]:
    return sorted(
        CandidateSkill.objects.filter(candidate=profile)
        .order_by("skill__name")
        .values_list("skill__name", flat=True)
    )


def _job_skill_names(job: Job) -> list[str]:
    return list(
        JobSkill.objects.filter(job=job)
        .order_by("skill__name")
        .values_list("skill__name", flat=True)
    )


def candidate_input_for(profile: CandidateProfile) -> CandidateInput:
    """Build the matcher input from persisted candidate data only.

    Skills come from ``CandidateSkill`` (the merged evidence-resolved
    set); no new skills are inferred. Experience stays ``None`` when
    unknown. Domain keywords come from the stored extraction.
    """
    return CandidateInput.from_iterables(
        skills=_candidate_skill_names(profile),
        domain_keywords=list(profile.extracted_domain_keywords or []),
        total_experience_years=_dec(profile.total_experience_years),
    )


def job_input_for(job: Job) -> JobInput:
    """Build the matcher input from a Job row and its JobSkill rows."""
    return JobInput.from_iterables(
        skills=_job_skill_names(job),
        domain_keywords=list(job.domain_keywords or []),
        experience_min_years=_dec(job.experience_min_years),
        experience_max_years=_dec(job.experience_max_years),
    )


def eligible_jobs() -> list[Job]:
    """Jobs eligible for matching: active only (SPEC feed rule)."""
    return list(Job.objects.filter(is_active=True).order_by("id"))


def fit_corpus_vectorizer(jobs: list[Job]) -> TfidfVectorizer:
    """Fit IDF once over the eligible job skill corpus.

    Deterministic: jobs are already ordered by id; each job contributes
    one document = its canonical skill-name set. An empty corpus yields
    ``fit(())`` — uniform weights, explicitly unfitted.
    """
    return TfidfVectorizer.fit([_job_skill_names(job) for job in jobs])


def _job_corpus_fingerprint(jobs: list[Job]) -> str:
    """Hash of every job-side scoring input, not just job ids.

    Covers per job: id, is_active, experience bounds, domain keywords,
    and the canonical skill-name set — the full JobInput content plus
    eligibility. JobSkill rows are read fresh here; writers mutate them
    only while holding the parent Job row lock, so under the shared
    locking contract these reads are stable.
    """
    payload = repr(
        [
            (
                job.id,
                job.is_active,
                str(job.experience_min_years),
                str(job.experience_max_years),
                sorted(job.domain_keywords or []),
                _job_skill_names(job),
                job.is_sponsored,
                str(job.sponsored_boost),
            )
            for job in jobs
        ]
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _input_fingerprint(profile: CandidateProfile, jobs: list[Job]) -> str:
    """Hash of every input that can change a score for this run.

    Includes the matcher identity (skill signal + embedding model) so a
    configuration change is detected as input drift, not silently
    accepted.
    """
    payload = repr(
        (
            str(profile.updated_at),
            str(profile.total_experience_years),
            sorted(profile.extracted_domain_keywords or []),
            _candidate_skill_names(profile),
            _job_corpus_fingerprint(jobs),
            cache_service.matcher_identity(),
        )
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def score_candidate_for_jobs(
    profile: CandidateProfile,
    jobs: list[Job] | None = None,
):
    """Score one candidate against eligible jobs (compute only, no writes).

    Returns ``(scoring_context, scored)``: the context is the fitted
    ``TfidfVectorizer`` on the default path, or a fitted
    ``SkillEmbeddingIndex`` when ``MATCHER_SKILL_SIGNAL == "embedding"``
    (Gate-8 experiment — embeddings are computed in memory per run;
    nothing is persisted). ``scored`` is the deterministically ordered
    ``ScoredJob`` list either way.
    """
    from django.conf import settings

    jobs = eligible_jobs() if jobs is None else jobs
    candidate = candidate_input_for(profile)
    pairs = [(job.id, job_input_for(job)) for job in jobs]

    if getattr(settings, "MATCHER_SKILL_SIGNAL", "tfidf") == "embedding":
        # Lazy imports: torch/sentence-transformers load only on this
        # opt-in experimental path, never on the default TF-IDF path.
        from api.matching.embeddings import (
            SentenceTransformerProvider,
            SkillEmbeddingIndex,
            score_batch_v1,
        )

        provider = SentenceTransformerProvider(
            model_name=getattr(
                settings,
                "MATCHER_EMBEDDING_MODEL",
                "sentence-transformers/all-MiniLM-L6-v2",
            )
        )
        index = SkillEmbeddingIndex(provider).fit(
            job_input.skills for _, job_input in pairs
        )
        return index, score_batch_v1(candidate, pairs, index)

    vectorizer = fit_corpus_vectorizer(jobs)
    return vectorizer, score_batch(candidate, pairs, vectorizer)


def _scoring_context_meta(context) -> dict:
    """Outcome-dict metadata for whichever scoring context was used."""
    from api.matching import TfidfVectorizer

    if isinstance(context, TfidfVectorizer):
        return {
            "skill_signal": "tfidf",
            "vectorizer_corpus_fitted": context.is_corpus_fitted,
            "corpus_size": context.document_count,
        }
    # Embedding experiment path (lazy import keeps torch out of the
    # default path).
    from api.matching.embeddings import SkillEmbeddingIndex

    assert isinstance(context, SkillEmbeddingIndex)
    return {
        "skill_signal": "embedding",
        "embedding_model": context.model_name,
        "embedding_dimension": context.dimension,
        "corpus_size": context.fitted_skill_count,
    }


def _to_decimal(value: float) -> Decimal:
    return Decimal(str(value)).quantize(_SCORE_QUANTUM)


def _persist_scores(
    profile: CandidateProfile,
    scored: list[ScoredJob],
    jobs_by_id: dict[int, Job],
) -> list[MatchScore]:
    """Upsert MatchScore rows and delete rows for ineligible jobs.

    Caller must hold ``transaction.atomic`` and the profile row lock.
    Returns the persisted MatchScore rows (for post-commit cache
    population); their field values are the authoritative cache payload.

    Gate 7: ``base_score`` and the component scores are the pure
    organic result — sponsorship never touches them. ``final_score``
    adds the job's sponsored boost only when the Gate-7 eligibility
    rules pass (``api.sponsorship.final_score``).
    """
    rows = []
    for s in scored:
        job = jobs_by_id[s.job_id]
        base = _to_decimal(s.result.total_score)
        rows.append(
            MatchScore(
                candidate=profile,
                job_id=s.job_id,
                base_score=base,
                final_score=sponsorship.final_score(
                    base, job.is_sponsored, job.sponsored_boost
                ),
                skill_similarity=_to_decimal(s.result.skill_similarity),
                experience_match=_to_decimal(s.result.experience_match),
                keyword_overlap=_to_decimal(s.result.keyword_overlap),
            )
        )
    if rows:
        MatchScore.objects.bulk_create(
            rows,
            update_conflicts=True,
            unique_fields=["candidate", "job"],
            update_fields=[
                "base_score",
                "final_score",
                "skill_similarity",
                "experience_match",
                "keyword_overlap",
                "updated_at",
            ],
        )
    # Stale rows: scores for jobs no longer in the eligible set are
    # removed so a closed job cannot surface a fresh-looking match.
    eligible_ids = [s.job_id for s in scored]
    MatchScore.objects.filter(candidate=profile).exclude(
        job_id__in=eligible_ids
    ).delete()
    return rows


def compute_and_persist_matches(profile_id: int) -> dict:
    """Full Gate-4 scoring run for one candidate. Called by Celery task.

    Returns a status dict. Raises only on unexpected DB errors so
    Celery retry conventions apply.

    Locking contract (shared with all scoring-input writers):

    - CandidateProfile row first (``select_for_update``).
    - Then Job rows in ascending id order (``select_for_update``).
    - CandidateSkill/CandidateSkillEvidence writers must hold the
      profile lock; Job/JobSkill/domain_keywords/experience/is_active
      writers must hold the corresponding Job row lock.
    - No writer locks jobs-then-profile, so profile-then-jobs(id) order
      is deadlock-free.

    All scoring inputs are read AFTER the locks are held, so the
    fingerprint before/after is defensive validation, not the primary
    guard -- the row locks are what prevent the final-check-to-commit
    race (a writer cannot commit between check and commit because it
    blocks on the same rows we hold).

    Cache (Gate 5): match generations are captured BEFORE the
    transaction; a score epoch is advanced INSIDE it (under the
    profile row lock, so epoch order == commit order) and, after a
    successful commit, the persisted rows populate ``match:{uid}:{jid}``
    and ``match:{uid}:top50`` stamped with those values. "stale"/failed
    runs write nothing to the cache. The epoch fences overlapping runs:
    a delayed post-commit write from an older run carries a lower epoch
    and readers reject it. Cache failures are logged and swallowed
    inside ``cache_service`` (epoch failure degrades to -1 → misses).
    """
    generations = cache_service.capture_match_generations(profile_id)
    with transaction.atomic():
        profile = (
            CandidateProfile.objects.select_for_update()
            .select_related("user")
            .get(pk=profile_id)
        )
        # Eligible ids first (unlocked read is fine — membership is
        # re-filtered under the row locks below), then lock the job
        # rows in deterministic id order.
        eligible_ids = list(
            Job.objects.filter(is_active=True)
            .order_by("id")
            .values_list("id", flat=True)
        )
        jobs = list(
            Job.objects.select_for_update()
            .filter(pk__in=eligible_ids, is_active=True)
            .order_by("id")
        )
        before = _input_fingerprint(profile, jobs)

        vectorizer, scored = score_candidate_for_jobs(profile, jobs)

        # Defensive re-validation (locks already prevent changes to
        # locked rows; this catches contract-violating writers).
        profile.refresh_from_db()
        after = _input_fingerprint(profile, jobs)
        if after != before:
            return {
                "status": "stale",
                "candidate_id": profile_id,
                "reason": "inputs changed during scoring; newer run required",
            }

        # Phantom-insertion guard: re-query CURRENT eligible job ids.
        # The fingerprint above only covers the locked job set; a new
        # active Job committed after our initial read is invisible to
        # it. Under READ COMMITTED this fresh SELECT sees it. If the
        # eligible set changed, abort with zero writes — the next run
        # scores the complete set. NOTE: this detects insertions
        # committed BEFORE this check only; an insertion committing
        # after it (but before our COMMIT) is still possible and is
        # handled by the next triggered run — no absolute
        # latest-state guarantee is claimed.
        current_ids = set(
            Job.objects.filter(is_active=True).values_list("id", flat=True)
        )
        if current_ids != {j.id for j in jobs}:
            return {
                "status": "stale",
                "candidate_id": profile_id,
                "reason": "eligible job set changed during scoring",
            }

        jobs_by_id = {j.id: j for j in jobs}
        rows = _persist_scores(profile, scored, jobs_by_id)
        # Fencing token for the post-commit cache write. Advanced inside
        # the transaction while holding the profile row lock, so epoch
        # order equals commit order across overlapping runs. A Redis
        # failure returns -1 (payloads then degrade to misses).
        score_epoch = cache_service.advance_score_epoch(profile_id)
        outcome = {
            "status": "completed",
            "candidate_id": profile_id,
            "jobs_scored": len(scored),
            "scores_written": len(rows),
            "computed_at": timezone.now().isoformat(),
            **_scoring_context_meta(vectorizer),
        }

    # Past this point the transaction has committed. Populate the match
    # caches from the persisted rows only — never from in-memory scores.
    # Sponsored job ids come from the locked job rows so the top-50
    # ordering applies the Gate-7 placement cap and payloads carry
    # ``is_sponsored``.
    sponsored_ids = {j.id for j in jobs if j.is_sponsored}
    cache_service.store_match_results(
        profile.id, generations, rows, score_epoch, sponsored_job_ids=sponsored_ids
    )
    return outcome


def match_score_for(candidate_id: int, job_id: int) -> MatchScore | None:
    """Authoritative DB fallback for one persisted match score.

    Inactive jobs are never eligible matches: a MatchScore row for a
    deactivated job may still exist until the next scoring run deletes
    it, so the fallback filters on ``job__is_active`` rather than
    relying on row deletion.
    """
    result: MatchScore | None = MatchScore.objects.filter(
        candidate_id=candidate_id, job_id=job_id, job__is_active=True
    ).first()
    return result


def top_match_scores(
    profile: CandidateProfile, limit: int = cache_service.TOP_MATCHES_LIMIT
) -> list[MatchScore]:
    """Authoritative DB fallback for the ranked top-N match list.

    Ordering: ``final_score`` descending, ties broken by ``job_id``
    ascending, with the Gate-7 sponsored placement cap applied
    (``api.sponsorship.rank_with_sponsored_cap``). ``is_sponsored`` is
    read via ``select_related("job")`` — one join, no N+1.
    """
    scores = MatchScore.objects.filter(
        candidate=profile, job__is_active=True
    ).select_related("job")
    entries = [
        sponsorship.RankEntry(
            job_id=ms.job_id,
            final_score=ms.final_score,
            is_sponsored=ms.job.is_sponsored,
            item=ms,
        )
        for ms in scores
    ]
    ranked = sponsorship.rank_with_sponsored_cap(entries)
    return [e.item for e in ranked[:limit]]
