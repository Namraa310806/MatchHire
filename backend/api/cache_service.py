"""Centralized cache layer for match scores and job listings (Gate 5).

PostgreSQL remains the authoritative store; this module is a disposable
performance layer on top of the Django cache backend (Redis in
deployment, locmem in tests). Three key families per the SPEC contract:

- ``match:{candidate_id}:{job_id}``  — one persisted MatchScore (24h)
- ``match:{candidate_id}:top50``     — top-50 ranked scores (24h)
- ``jobs:list:{filter_hash}``        — one canonical job-list page (1h)

``candidate_id`` is the ``CandidateProfile`` id — the same identifier
``MatchScore.candidate`` and the ``compute_matches`` task use.

Consistency model — generation counters plus a per-run score epoch:

- ``match:cgen:{candidate_id}`` is bumped by candidate-side mutations
  (resume extraction, GitHub sync/disconnect). Every match payload
  embeds the generations captured when it was written; a read whose
  stored generations differ from the current counters is a miss.
- ``match:jgen`` is bumped by job-side mutations (insert, content
  update, deactivation). It is embedded in every match payload, so a
  job change conservatively invalidates ALL candidates' match caches
  (per-job invalidation would need unbounded SCAN/KEYS — rejected).
- ``match:epoch:{candidate_id}`` is bumped INSIDE the scoring
  transaction by every successful ``compute_and_persist_matches`` run.
  Because scoring runs serialize on the profile row lock, epoch order
  equals commit order; a delayed post-commit cache write from an older
  run carries a lower epoch and is rejected — overlapping tasks cannot
  overwrite a newer result.
- Every match payload also embeds the ``matcher_identity`` (skill
  signal + embedding model) that produced it; a read under a different
  ``MATCHER_SKILL_SIGNAL``/``MATCHER_EMBEDDING_MODEL`` configuration is
  a miss, so flipping the experimental flag can never serve scores
  computed by the other matcher.
- ``jobs:list:gen`` is bumped by the same job mutations and embedded
  in every job-list payload.

Staleness bound (honest statement): invalidation is NOT atomic with
the database commit — Redis and PostgreSQL cannot share a transaction.
A fill that read pre-commit data and writes after commit but before
the generation INCR produces a payload stamped with the still-current
generation, servable until the INCR lands (typically sub-second; the
invalidation call immediately follows the commit in the same task).
If the INCR itself fails, the entry lives until TTL (24h match /
1h job-list). Reads during a full Redis outage are misses (DB
fallback), so outage-correlated invalidation failure cannot serve
stale data; partial failures (write ok, incr fails) are bounded by
TTL. This is the documented bounded-staleness contract — "never
serves stale" is NOT claimed.

Failure behavior: every public function degrades to a miss/no-op with
logging. Redis outages never raise into callers and never affect
PostgreSQL correctness; stale entries are bounded by TTL.

Serialization: UTF-8 JSON envelopes ``{"v": 1, "gen": ..., "data": ...}``.
Scores are stored as decimal strings to preserve MatchScore precision.
"""

import hashlib
import json
import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from django.core.cache import cache
from django.utils import timezone

from api.models import MatchScore
from api.sponsorship import RankEntry, rank_with_sponsored_cap

logger = logging.getLogger(__name__)

# Centralized TTLs (seconds). Never scatter these as magic numbers.
MATCH_ENTRY_TTL = 24 * 60 * 60  # match:{uid}:{jid}
TOP50_TTL = 24 * 60 * 60  # match:{uid}:top50
JOBS_LIST_TTL = 60 * 60  # jobs:list:{filter_hash}
GENERATION_TTL = 30 * 24 * 60 * 60  # generation counters outlive payloads

TOP_MATCHES_LIMIT = 50
_PAYLOAD_VERSION = 1

# Generation counter keys (never expire within any payload's lifetime).
_CANDIDATE_GEN_PREFIX = "match:cgen:"
_SCORE_EPOCH_PREFIX = "match:epoch:"
_JOB_MATCH_GEN_KEY = "match:jgen"
_JOB_LIST_GEN_KEY = "jobs:list:gen"


@dataclass(frozen=True)
class MatchGenerations:
    """Generation snapshot embedded in match-cache payloads."""

    candidate: int
    jobs: int


def matcher_identity() -> str:
    """Identity of the configured skill-similarity signal.

    ``"tfidf"`` for the production matcher; ``"embedding:<model>"`` for
    the Gate-8 experiment (includes the exact model identifier so a
    model swap also invalidates). Read from Django settings on every
    call — settings are static per process, so this is cheap and always
    reflects the active configuration.
    """
    from django.conf import settings

    signal = getattr(settings, "MATCHER_SKILL_SIGNAL", "tfidf")
    if signal == "embedding":
        from api.matching.embeddings.sentence_transformers import (
            DEFAULT_MODEL_NAME,
        )

        model = getattr(settings, "MATCHER_EMBEDDING_MODEL", DEFAULT_MODEL_NAME)
        return f"embedding:{model}"
    return str(signal)


def _match_score_key(candidate_id: int, job_id: int) -> str:
    return f"match:{candidate_id}:{job_id}"


def _top50_key(candidate_id: int) -> str:
    return f"match:{candidate_id}:top50"


def _jobs_list_key(filter_hash: str) -> str:
    return f"jobs:list:{filter_hash}"


def _candidate_gen_key(candidate_id: int) -> str:
    return f"{_CANDIDATE_GEN_PREFIX}{candidate_id}"


def _score_epoch_key(candidate_id: int) -> str:
    return f"{_SCORE_EPOCH_PREFIX}{candidate_id}"


# ---------------------------------------------------------------------------
# Generations
# ---------------------------------------------------------------------------


def _read_generation(key: str) -> int | None:
    """Current generation value; ``None`` when the backend is unreadable.

    A missing key means the family was never invalidated (generation 0).
    """
    try:
        value = cache.get(key)
    except Exception as exc:  # noqa: BLE001 - cache is disposable
        logger.debug("cache generation read failed for %s: %s", key, exc)
        return None
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning("cache generation %s has malformed value %r", key, value)
        return None


def _increment(key: str) -> int | None:
    """Atomically increment a counter; ``None`` on backend failure."""
    try:
        cache.add(key, 0, timeout=GENERATION_TTL)
        value = cache.incr(key)
        try:
            cache.touch(key, timeout=GENERATION_TTL)
        except Exception:  # noqa: BLE001 - TTL refresh is best-effort
            pass
        return int(value)
    except Exception as exc:  # noqa: BLE001 - counter is disposable
        logger.error("cache counter increment failed for %s: %s", key, exc)
        return None


def _bump_generation(key: str) -> bool:
    """Atomically increment a generation counter. Returns success."""
    return _increment(key) is not None


def advance_score_epoch(candidate_id: int) -> int:
    """Advance the candidate's scoring epoch; returns the new epoch.

    Called INSIDE the scoring transaction (under the profile row lock)
    by every successful ``compute_and_persist_matches`` run, so epoch
    order equals commit order. A delayed cache write from an older run
    carries a lower epoch and is rejected by readers — this is the
    fencing token for overlapping scoring tasks. Returns -1 on backend
    failure (never equals a real epoch >= 0, so payloads written during
    an outage degrade to misses, not stale hits).
    """
    epoch = _increment(_score_epoch_key(candidate_id))
    return epoch if epoch is not None else -1


def capture_match_generations(candidate_id: int) -> MatchGenerations:
    """Snapshot match generations BEFORE reading PostgreSQL.

    Writers stamp payloads with this snapshot; any invalidation that
    commits after this point makes the payload a miss. Unreadable
    counters degrade to 0 (fresh data is still correct to serve).
    """
    candidate = _read_generation(_candidate_gen_key(candidate_id))
    jobs = _read_generation(_JOB_MATCH_GEN_KEY)
    return MatchGenerations(
        candidate=candidate if candidate is not None else 0,
        jobs=jobs if jobs is not None else 0,
    )


def _current_match_generations(candidate_id: int) -> MatchGenerations | None:
    """Current generations for read validation; ``None`` on backend error."""
    candidate = _read_generation(_candidate_gen_key(candidate_id))
    jobs = _read_generation(_JOB_MATCH_GEN_KEY)
    if candidate is None or jobs is None:
        return None
    return MatchGenerations(candidate=candidate, jobs=jobs)


# ---------------------------------------------------------------------------
# Payload (de)serialization
# ---------------------------------------------------------------------------


def _encode(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def _decode(raw: Any) -> dict[str, Any] | None:
    """Parse a cache value; malformed payloads are misses, never crashes."""
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str):
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        logger.debug("cache payload is not valid JSON; treating as miss")
        return None
    if not isinstance(payload, dict) or payload.get("v") != _PAYLOAD_VERSION:
        return None
    if not isinstance(payload.get("data"), (dict, list)):
        return None
    return payload


def _read_payload(key: str) -> dict[str, Any] | None:
    try:
        raw = cache.get(key)
    except Exception as exc:  # noqa: BLE001 - cache is disposable
        logger.debug("cache read failed for %s: %s", key, exc)
        return None
    return _decode(raw)


def _write_payload(key: str, payload: Mapping[str, Any], ttl: int) -> bool:
    try:
        cache.set(key, _encode(payload), timeout=ttl)
    except Exception as exc:  # noqa: BLE001 - write failure must not raise
        logger.warning("cache write failed for %s: %s", key, exc)
        return False
    return True


# ---------------------------------------------------------------------------
# Match caches
# ---------------------------------------------------------------------------


def _score_payload(score: MatchScore, *, is_sponsored: bool = False) -> dict[str, Any]:
    """Serialize one persisted MatchScore (decimal-exact strings).

    ``is_sponsored`` comes from the caller's job-side knowledge —
    MatchScore rows do not denormalize it (it lives on ``Job``).
    """
    return {
        "job_id": score.job_id,
        "is_sponsored": is_sponsored,
        "base_score": str(score.base_score),
        "final_score": str(score.final_score),
        "skill_similarity": (
            str(score.skill_similarity) if score.skill_similarity is not None else None
        ),
        "experience_match": (
            str(score.experience_match) if score.experience_match is not None else None
        ),
        "keyword_overlap": (
            str(score.keyword_overlap) if score.keyword_overlap is not None else None
        ),
        "computed_at": (
            score.computed_at.isoformat() if score.computed_at else None
        ),
        "updated_at": score.updated_at.isoformat() if score.updated_at else None,
    }


def store_match_results(
    candidate_id: int,
    generations: MatchGenerations,
    scores: Sequence[MatchScore],
    score_epoch: int,
    sponsored_job_ids: Collection[int],
) -> None:
    """Populate individual + top-50 match caches after DB commit.

    ``generations`` MUST be the snapshot captured before scoring started
    (see ``capture_match_generations``) so in-flight invalidations reject
    this write. ``score_epoch`` MUST be the value returned by
    ``advance_score_epoch`` inside the scoring transaction — it fences
    this write against older overlapping runs: if a newer run already
    committed (higher epoch) or an invalidation landed, this write is
    skipped entirely so it cannot clobber newer payloads. ``scores``
    are the persisted MatchScore rows; values are never recomputed here.

    ``sponsored_job_ids`` is REQUIRED (Gate 7): the set of job ids that
    are sponsored, used both for the ``is_sponsored`` payload flag and
    for the sponsored placement cap on the top-50 ordering. It is a
    required parameter — never derived here — so callers cannot
    silently mislabel sponsored jobs as organic. Pass an empty set when
    no scored job is sponsored.
    Failures are logged and swallowed — a cache outage must not fail a
    successful scoring run.
    """
    if not _match_writes_current(candidate_id, generations, score_epoch):
        logger.debug(
            "match cache write superseded for candidate=%s; skipping",
            candidate_id,
        )
        return
    gen = {
        "c": generations.candidate,
        "j": generations.jobs,
        "e": score_epoch,
        "m": matcher_identity(),
    }
    computed_at = timezone.now().isoformat()
    sponsored = frozenset(sponsored_job_ids)

    entries = []
    for score in scores:
        data = _score_payload(score, is_sponsored=score.job_id in sponsored)
        payload = {
            "v": _PAYLOAD_VERSION,
            "gen": gen,
            "data": data,
        }
        _write_payload(
            _match_score_key(candidate_id, score.job_id), payload, MATCH_ENTRY_TTL
        )
        entries.append(
            RankEntry(
                job_id=score.job_id,
                final_score=score.final_score,
                is_sponsored=score.job_id in sponsored,
                item=data,
            )
        )

    # Gate 7: the top-50 order applies the sponsored placement cap on
    # top of the (-final_score, job_id) ordering — same rule as the DB
    # fallback in matching_service.top_match_scores.
    top = rank_with_sponsored_cap(entries)[:TOP_MATCHES_LIMIT]
    top_payload = {
        "v": _PAYLOAD_VERSION,
        "gen": gen,
        "data": {
            "items": [e.item for e in top],
            "computed_at": computed_at,
        },
    }
    _write_payload(_top50_key(candidate_id), top_payload, TOP50_TTL)
    logger.debug(
        "match cache populated: candidate=%s entries=%s top50=%s",
        candidate_id,
        len(scores),
        len(top),
    )


def _match_writes_current(
    candidate_id: int, generations: MatchGenerations, score_epoch: int
) -> bool:
    """Pre-write fence: all counters must still match this run's stamps.

    Called once before populating match caches. If a newer scoring run
    committed (higher epoch) or a candidate/job invalidation landed
    since this run captured its generations, the write is skipped —
    an older run can never overwrite newer cache contents. Check-then-
    write is not atomic with the counters, so a mutation landing in the
    residual microsecond window can still produce a payload stamped
    with now-stale counters; readers reject those as misses (bounded
    staleness, see module docstring).
    """
    return (
        _read_generation(_candidate_gen_key(candidate_id)) == generations.candidate
        and _read_generation(_JOB_MATCH_GEN_KEY) == generations.jobs
        and _read_generation(_score_epoch_key(candidate_id)) == score_epoch
    )


def _match_payload_current(
    candidate_id: int, payload: dict[str, Any]
) -> bool:
    """True when the payload's generations AND score epoch are current.

    The epoch check is the fencing token: only the latest committed
    scoring run's epoch matches, so a delayed write from an older run
    is always a miss.
    """
    gen = payload.get("gen")
    current = _current_match_generations(candidate_id)
    epoch = _read_generation(_score_epoch_key(candidate_id))
    if current is None or epoch is None or not isinstance(gen, dict):
        return False
    return (
        gen.get("c") == current.candidate
        and gen.get("j") == current.jobs
        and gen.get("e") == epoch
        and gen.get("m") == matcher_identity()
    )


def get_match_score(candidate_id: int, job_id: int) -> dict[str, Any] | None:
    """Return the cached score payload, or ``None`` on miss/stale/error."""
    payload = _read_payload(_match_score_key(candidate_id, job_id))
    if payload is None or not _match_payload_current(candidate_id, payload):
        logger.debug("match score cache miss: candidate=%s job=%s", candidate_id, job_id)
        return None
    data = payload["data"]
    return data if isinstance(data, dict) else None


def get_top50_matches(candidate_id: int) -> list[dict[str, Any]] | None:
    """Return cached top-50 items, or ``None`` on miss/stale/error."""
    payload = _read_payload(_top50_key(candidate_id))
    if payload is None or not _match_payload_current(candidate_id, payload):
        logger.debug("top50 cache miss: candidate=%s", candidate_id)
        return None
    data = payload["data"]
    items = data.get("items") if isinstance(data, dict) else None
    return items if isinstance(items, list) else None


def invalidate_candidate_matches(candidate_id: int) -> None:
    """Invalidate ALL match cache entries for one candidate.

    Bumps the candidate generation; every ``match:{uid}:*`` payload
    stamped with the old generation becomes a miss on next read.
    """
    _bump_generation(_candidate_gen_key(candidate_id))


def invalidate_job_caches() -> None:
    """Invalidate job-derived caches after committed job mutations.

    Bumps the match-side job generation (all candidates' match payloads
    become misses — conservative, see module docstring) and the job-list
    generation. Call AFTER the mutating transaction commits.
    """
    _bump_generation(_JOB_MATCH_GEN_KEY)
    _bump_generation(_JOB_LIST_GEN_KEY)


# ---------------------------------------------------------------------------
# Job-list cache
# ---------------------------------------------------------------------------


def _canonicalize(value: Any) -> Any:
    """Canonical form for filter hashing: order-insensitive containers."""
    if isinstance(value, Mapping):
        return {str(k): _canonicalize(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_canonicalize(v) for v in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, default=str))
    return value


def jobs_list_filter_hash(
    *,
    page: int,
    page_size: int,
    ordering: str,
    filters: Mapping[str, Any],
) -> str:
    """Stable SHA-256 identity for one canonical job-list request.

    ``filters`` is the result-affecting filter mapping supplied by the
    caller (role type, company ids, domain, experience, location,
    search, ...). Pagination, page size and ordering are explicit
    arguments so they can never be forgotten. Equivalent filter
    combinations hash identically regardless of dict/list ordering.
    """
    canonical = {
        "filters": _canonicalize(dict(filters)),
        "ordering": ordering or "",
        "page": int(page),
        "page_size": int(page_size),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _jobs_list_payload_current(payload: dict[str, Any]) -> bool:
    gen = payload.get("gen")
    current = _read_generation(_JOB_LIST_GEN_KEY)
    return current is not None and gen == current


def get_jobs_list(
    *,
    page: int,
    page_size: int,
    ordering: str,
    filters: Mapping[str, Any],
) -> Any | None:
    """Return the cached job-list payload, or ``None`` on miss/stale."""
    key = _jobs_list_key(jobs_list_filter_hash(
        page=page, page_size=page_size, ordering=ordering, filters=filters
    ))
    payload = _read_payload(key)
    if payload is None or not _jobs_list_payload_current(payload):
        logger.debug("jobs list cache miss: hash=%s", key.rsplit(":", 1)[-1][:12])
        return None
    return payload["data"]


def set_jobs_list(
    *,
    page: int,
    page_size: int,
    ordering: str,
    filters: Mapping[str, Any],
    data: Any,
    ttl: int = JOBS_LIST_TTL,
) -> bool:
    """Cache a job-list response payload. ``data`` must be JSON-safe.

    Callers that need race protection should snapshot the generation
    BEFORE reading PostgreSQL (``jobs_list_generation_snapshot``) and
    write via ``set_jobs_list_with_generation``.
    """
    key = _jobs_list_key(jobs_list_filter_hash(
        page=page, page_size=page_size, ordering=ordering, filters=filters
    ))
    gen = _read_generation(_JOB_LIST_GEN_KEY)
    payload = {
        "v": _PAYLOAD_VERSION,
        "gen": gen if gen is not None else 0,
        "data": data,
    }
    return _write_payload(key, payload, ttl)


def jobs_list_generation_snapshot() -> int:
    """Generation to stamp a job-list fill that is about to read the DB.

    Read this BEFORE querying PostgreSQL; pass the value to
    ``set_jobs_list_with_generation`` so an invalidation landing mid-read
    produces a payload readers reject.
    """
    gen = _read_generation(_JOB_LIST_GEN_KEY)
    return gen if gen is not None else 0


def set_jobs_list_with_generation(
    *,
    page: int,
    page_size: int,
    ordering: str,
    filters: Mapping[str, Any],
    data: Any,
    generation: int,
    ttl: int = JOBS_LIST_TTL,
) -> bool:
    """Cache a job-list payload stamped with a pre-read generation.

    Re-checks that the generation is still current immediately before
    writing and skips the write otherwise — this shrinks (but, because
    check-then-write is not atomic with the INCR, does not eliminate)
    the commit→invalidation window documented in the module docstring.
    """
    current = _read_generation(_JOB_LIST_GEN_KEY)
    if current is None or current != generation:
        logger.debug(
            "jobs list fill superseded by invalidation; skipping write"
        )
        return False
    key = _jobs_list_key(jobs_list_filter_hash(
        page=page, page_size=page_size, ordering=ordering, filters=filters
    ))
    payload = {"v": _PAYLOAD_VERSION, "gen": generation, "data": data}
    return _write_payload(key, payload, ttl)
