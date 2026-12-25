"""Durable matching-work orchestration (Phase 4.2).

PostgreSQL is the source of truth for pending matching work; Redis and
Celery provide only fast wakeups. Every committed matching-relevant
change writes durable dirty state (``MatchCorpusState`` /
``CandidateMatchWork``) inside the same transaction — or immediately,
for autocommit admin paths — BEFORE any task dispatch is attempted.
Dispatch happens via ``transaction.on_commit``; if the broker publish
fails, the durable row survives and the periodic Beat sweep
(``drain_match_work``) recovers it. See docs/DECISIONS.md (Phase 4.2).

Claim/ack model (at-least-once, idempotent):

- ``mark_job_corpus_dirty`` bumps ``MatchCorpusState.generation``.
  ``drain_available_work`` drains the corpus in bounded candidate
  batches using ``pass_generation`` + ``cursor``; a pass is acknowledged
  (``drained_generation``) only when ``generation == pass_generation``
  at finalize time under the row lock, so a mark landing mid-pass
  starts a fresh pass instead of being cleared.
- ``mark_candidate_dirty`` bumps ``CandidateMatchWork.generation``.
  Workers claim rows (``claim_token``/``claim_expires_at``/
  ``claimed_generation``) and ack by writing
  ``acked_generation = claimed_generation`` — a mark arriving during
  compute bumps ``generation`` past the acked value, so newer work is
  never cleared by an older run.
- ``"stale"`` scoring outcomes and failures release the claim WITHOUT
  acking; the row stays dirty (with a retry backoff) for the next
  drain or sweep.

Scoring itself is never duplicated here: every recompute goes through
``api.matching_service.compute_and_persist_matches``, preserving the
profile/job row-lock contract, input fingerprint, score epoch, and
matcher-identity fencing.
"""

import logging
import uuid
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from api.models import (
    CandidateMatchWork,
    CandidateProfile,
    MatchCorpusState,
)

logger = logging.getLogger(__name__)

CORPUS_STATE_ID = 1


def _candidate_batch_size() -> int:
    return int(getattr(settings, "MATCH_DRAIN_CANDIDATE_BATCH_SIZE", 50))


def _corpus_batch_size() -> int:
    return int(getattr(settings, "MATCH_DRAIN_CORPUS_BATCH_SIZE", 25))


def _max_batches() -> int:
    return int(getattr(settings, "MATCH_DRAIN_MAX_BATCHES", 10))


def _claim_ttl() -> timedelta:
    return timedelta(
        seconds=int(getattr(settings, "MATCH_WORK_CLAIM_TTL_SECONDS", 600))
    )


def _retry_delay() -> timedelta:
    return timedelta(
        seconds=int(getattr(settings, "MATCH_WORK_RETRY_DELAY_SECONDS", 300))
    )


# ---------------------------------------------------------------------------
# Marking (called by ingestion, evidence, resume, admin, and management
# commands — always inside or alongside the mutating transaction)
# ---------------------------------------------------------------------------


def mark_job_corpus_dirty() -> None:
    """Durably record that the job corpus changed for matching.

    The generation bump joins the caller's transaction when one is
    active (commits atomically with the job writes) or commits
    immediately in autocommit. The drain wakeup is dispatched only
    after commit; a failed dispatch is logged, never raised — the
    durable row and the periodic sweep guarantee eventual processing.
    """
    with transaction.atomic():
        state, _created = MatchCorpusState.objects.get_or_create(pk=CORPUS_STATE_ID)
        MatchCorpusState.objects.filter(pk=state.pk).update(
            generation=F("generation") + 1
        )
        transaction.on_commit(_dispatch_drain)


def mark_candidate_dirty(candidate_id: int) -> None:
    """Durably record that one candidate's matching inputs changed.

    Same durability contract as ``mark_job_corpus_dirty``: the
    generation bump is transactional with the caller's writes and the
    wakeup dispatch is post-commit best-effort.
    """
    with transaction.atomic():
        row, created = CandidateMatchWork.objects.get_or_create(
            candidate_id=candidate_id, defaults={"generation": 1}
        )
        if not created:
            CandidateMatchWork.objects.filter(pk=row.pk).update(
                generation=F("generation") + 1
            )
        transaction.on_commit(_dispatch_drain)


def _dispatch_drain() -> None:
    """Best-effort task wakeup. Never raises: durable rows are truth."""
    try:
        from api.tasks import drain_match_work

        drain_match_work.apply_async(queue="match_queue")
    except Exception as exc:  # noqa: BLE001 - broker down; sweep recovers
        logger.warning(
            "match drain dispatch failed; periodic sweep will recover: %s",
            exc,
        )


# ---------------------------------------------------------------------------
# Drain orchestration (called by the drain_match_work Celery task)
# ---------------------------------------------------------------------------


def drain_available_work() -> dict[str, Any]:
    """Process bounded batches of durable matching work.

    Each iteration drains up to ``MATCH_DRAIN_CANDIDATE_BATCH_SIZE``
    candidate-work rows and up to ``MATCH_DRAIN_CORPUS_BATCH_SIZE``
    corpus-pass candidates, for at most ``MATCH_DRAIN_MAX_BATCHES``
    iterations per invocation. While claimable work remains, a
    continuation is dispatched so large backlogs drain without one
    unbounded task.
    """
    stats: dict[str, Any] = {
        "candidate_rows_claimed": 0,
        "corpus_candidates_processed": 0,
        "corpus_batches": 0,
        "batches": 0,
        "recomputed": 0,
        "failed": 0,
        "stale": 0,
    }
    processed: set[int] = set()

    for _ in range(_max_batches()):
        did_candidate = _drain_candidate_batch(stats, processed)
        did_corpus = _drain_corpus_batch(stats, processed)
        stats["batches"] += int(did_candidate) + int(did_corpus)
        if not (did_candidate or did_corpus):
            break

    continued = _work_remaining()
    stats["continued"] = continued
    if continued:
        _dispatch_drain()
    logger.info("match drain finished: %s", stats)
    return stats


def _work_remaining() -> bool:
    """True when claimable durable work exists right now.

    Work held under an unexpired claim (live or crashed worker) does
    not count — its owner or the post-expiry sweep continues it, so
    chaining here would only busy-loop.
    """
    now = timezone.now()
    if _claimable_candidate_work_exists(now):
        return True
    try:
        state = MatchCorpusState.objects.get(pk=CORPUS_STATE_ID)
    except MatchCorpusState.DoesNotExist:
        return False
    return state.generation > state.drained_generation and (
        state.claim_expires_at is None or state.claim_expires_at <= now
    )


def _claimable_candidate_work_exists(now) -> bool:
    return bool(
        CandidateMatchWork.objects.filter(generation__gt=F("acked_generation"))
        .filter(Q(claim_expires_at__isnull=True) | Q(claim_expires_at__lt=now))
        .exists()
    )


def _for_update(qs, *, skip_locked: bool = False):
    """Row-lock a queryset when the backend supports it.

    ``skip_locked`` is used only where supported (PostgreSQL); on
    SQLite ``select_for_update`` is a documented no-op and tests are
    single-threaded, so claim correctness there is verified logically,
    not by real lock contention.
    """
    if not connection.features.has_select_for_update:
        return qs
    if skip_locked and connection.features.has_select_for_update_skip_locked:
        return qs.select_for_update(skip_locked=True)
    return qs.select_for_update()


def _compute_candidate(profile_id: int) -> tuple[str | None, Exception | None]:
    """Run the matching service for one candidate.

    Returns ``(status, None)`` where status is the service outcome
    (``completed``/``stale``/``skipped``), or ``(None, exc)`` on
    failure. The matching service owns all scoring/persistence logic.
    """
    try:
        from api.matching_service import compute_and_persist_matches

        result = compute_and_persist_matches(profile_id)
        return str(result.get("status")), None
    except CandidateProfile.DoesNotExist:
        return "skipped", None
    except Exception as exc:  # noqa: BLE001 - per-candidate isolation
        logger.warning("match recompute failed for candidate %s: %s", profile_id, exc)
        return None, exc


def _tally(stats: dict[str, Any], status: str | None, error) -> None:
    if error is not None:
        stats["failed"] += 1
    elif status == "stale":
        stats["stale"] += 1
    else:
        stats["recomputed"] += 1


# ---------------------------------------------------------------------------
# Candidate-specific work
# ---------------------------------------------------------------------------


def _drain_candidate_batch(stats: dict[str, Any], processed: set[int]) -> bool:
    """Claim and process up to the configured batch of dirty rows."""
    now = timezone.now()
    token = uuid.uuid4().hex
    expires = now + _claim_ttl()

    with transaction.atomic():
        rows = list(
            _for_update(
                CandidateMatchWork.objects.filter(generation__gt=F("acked_generation"))
                .filter(Q(claim_expires_at__isnull=True) | Q(claim_expires_at__lt=now))
                .order_by("id"),
                skip_locked=True,
            )[: _candidate_batch_size()]
        )
        for row in rows:
            row.claim_token = token
            row.claimed_generation = row.generation
            row.claim_expires_at = expires
            row.save(
                update_fields=[
                    "claim_token",
                    "claimed_generation",
                    "claim_expires_at",
                    "updated_at",
                ]
            )

    for row in rows:
        processed.add(row.candidate_id)
        stats["candidate_rows_claimed"] += 1
        status, error = _compute_candidate(row.candidate_id)
        _tally(stats, status, error)
        _finish_candidate_work(row.pk, token, status, error)
    return bool(rows)


def _try_claim_candidate_row(
    profile_id: int, now, token: str
) -> CandidateMatchWork | None:
    """Claim a candidate's dirty work row for the corpus path.

    Returns the claimed row, or ``None`` when there is no dirty row or
    another worker holds the claim. Caller must be inside
    ``transaction.atomic``.
    """
    row: CandidateMatchWork | None = _for_update(
        CandidateMatchWork.objects.filter(candidate_id=profile_id)
    ).first()
    if row is None or row.generation <= row.acked_generation:
        return None
    if row.claim_expires_at is not None and row.claim_expires_at > now:
        return None
    row.claim_token = token
    row.claimed_generation = row.generation
    row.claim_expires_at = now + _claim_ttl()
    row.save(
        update_fields=[
            "claim_token",
            "claimed_generation",
            "claim_expires_at",
            "updated_at",
        ]
    )
    return row


def _finish_candidate_work(
    work_id: int,
    token: str,
    status: str | None,
    error: Exception | None,
) -> None:
    """Ack or release a claimed work row.

    Ack writes ``acked_generation = claimed_generation``: if a newer
    mark bumped ``generation`` during compute, the row stays dirty.
    ``"stale"`` and failures release the claim with a retry backoff —
    never an ack — so unfinished work remains eligible.
    """
    acked = status in ("completed", "skipped")
    with transaction.atomic():
        row = (
            CandidateMatchWork.objects.select_for_update()
            .filter(pk=work_id, claim_token=token)
            .first()
        )
        if row is None:
            return  # claim lost (expired and re-claimed); owner acks
        claimed_generation = row.claimed_generation
        row.claim_token = ""
        row.claimed_generation = None
        if acked:
            row.acked_generation = (
                claimed_generation if claimed_generation is not None else row.generation
            )
            row.claim_expires_at = None
        else:
            row.claim_expires_at = timezone.now() + _retry_delay()
            if error is not None:
                row.attempts += 1
                row.last_error = str(error)[:1000]
        row.save(
            update_fields=[
                "acked_generation",
                "claim_token",
                "claimed_generation",
                "claim_expires_at",
                "attempts",
                "last_error",
                "updated_at",
            ]
        )


# ---------------------------------------------------------------------------
# Global job-corpus work
# ---------------------------------------------------------------------------


def _lock_corpus_state() -> MatchCorpusState:
    """Fetch the singleton row under a row lock, creating it if needed."""
    state: MatchCorpusState
    try:
        state = MatchCorpusState.objects.select_for_update().get(pk=CORPUS_STATE_ID)
        return state
    except MatchCorpusState.DoesNotExist:
        pass
    try:
        with transaction.atomic():
            state = MatchCorpusState.objects.create(pk=CORPUS_STATE_ID)
    except IntegrityError:
        state = MatchCorpusState.objects.select_for_update().get(pk=CORPUS_STATE_ID)
    return state


def _release_corpus_claim(state: MatchCorpusState) -> None:
    state.claim_token = ""
    state.claim_expires_at = None


def _drain_corpus_batch(stats: dict[str, Any], processed: set[int]) -> bool:
    """Process one bounded batch of the corpus drain pass.

    Returns True when a batch ran (claim acquired and candidates
    iterated), False when there is no claimable corpus work.
    """
    now = timezone.now()
    token = uuid.uuid4().hex
    batch_size = _corpus_batch_size()

    with transaction.atomic():
        state = _lock_corpus_state()
        if state.generation <= state.drained_generation:
            return False
        if state.claim_expires_at is not None and state.claim_expires_at > now:
            return False  # another worker is mid-batch
        if state.pass_generation != state.generation:
            # New pass: (re)start from the beginning for this generation.
            state.pass_generation = state.generation
            state.cursor = 0
        state.claim_token = token
        state.claim_expires_at = now + _claim_ttl()
        state.save(
            update_fields=[
                "pass_generation",
                "cursor",
                "claim_token",
                "claim_expires_at",
                "updated_at",
            ]
        )
        cursor = state.cursor

    ids = list(
        CandidateProfile.objects.filter(id__gt=cursor)
        .order_by("id")
        .values_list("id", flat=True)[:batch_size]
    )

    for profile_id in ids:
        if profile_id in processed:
            continue
        processed.add(profile_id)
        stats["corpus_candidates_processed"] += 1
        row_token = uuid.uuid4().hex
        with transaction.atomic():
            claimed = _try_claim_candidate_row(profile_id, timezone.now(), row_token)
        status, error = _compute_candidate(profile_id)
        _tally(stats, status, error)
        if claimed is not None:
            _finish_candidate_work(claimed.pk, row_token, status, error)

    stats["corpus_batches"] += 1
    _finalize_corpus_batch(token, ids, batch_size)
    return True


def _finalize_corpus_batch(token: str, batch_ids: list[int], batch_size: int) -> None:
    """Advance cursor or acknowledge the pass under the row lock.

    The pass is acked (``drained_generation``) only when no newer
    generation was marked while the batch ran; otherwise a fresh pass
    is armed so newer work is never cleared by an older drain.
    """
    exhausted = len(batch_ids) < batch_size
    with transaction.atomic():
        state = MatchCorpusState.objects.select_for_update().get(pk=CORPUS_STATE_ID)
        if state.claim_token != token:
            logger.info(
                "match corpus claim lost before finalize; another worker owns the pass"
            )
            return
        if not exhausted:
            state.cursor = batch_ids[-1]
            _release_corpus_claim(state)
            state.save(
                update_fields=[
                    "cursor",
                    "claim_token",
                    "claim_expires_at",
                    "updated_at",
                ]
            )
            return
        _release_corpus_claim(state)
        if state.generation == state.pass_generation:
            state.drained_generation = state.pass_generation
            state.pass_generation = None
            state.cursor = 0
            state.save(
                update_fields=[
                    "drained_generation",
                    "pass_generation",
                    "cursor",
                    "claim_token",
                    "claim_expires_at",
                    "updated_at",
                ]
            )
        else:
            # A newer corpus generation arrived mid-pass: never ack it.
            state.pass_generation = state.generation
            state.cursor = 0
            state.save(
                update_fields=[
                    "pass_generation",
                    "cursor",
                    "claim_token",
                    "claim_expires_at",
                    "updated_at",
                ]
            )
