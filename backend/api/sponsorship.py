"""Sponsored ranking rules (Phase 4 Gate 7).

Organic matching is untouched: the v0 engine produces ``base_score``
exactly as before. Sponsorship only adjusts ``final_score`` at
persistence time and re-orders the ranked output — it can never
fabricate relevance.

Approved rules (recorded in ``docs/DECISIONS.md``, Phase 4 Gate 7):

- Eligibility: ``Job.is_sponsored`` AND ``Job.sponsored_boost`` a
  finite Decimal in ``[0.0, 0.15]`` AND ``base_score >= 0.40``.
- Boost: ``final_score = min(base_score + sponsored_boost, 1.0)``;
  ineligible jobs or missing/invalid boost data contribute ``0.0``
  (fail-safe, deterministic).
- Cap: at most ``SPONSORED_RANK_CAP`` sponsored entries inside the
  first ``SPONSORED_RANK_WINDOW`` positions of the ranked list —
  STRICT, with no exceptions. Excess sponsored entries are demoted to
  position ``WINDOW + 1`` onward when enough non-deferred entries
  exist to fill the window; when they cannot be placed beyond the
  window (small or sponsored-saturated feeds), they are EXCLUDED from
  the returned ranking rather than allowed to violate the cap.
- Tie-break: ``final_score`` descending, ``job_id`` ascending — the
  pre-existing deterministic rule. SPEC's posted-date tie-break was
  explicitly not adopted (see DECISIONS.md).
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# Approved Gate 7 constants — do not tune without a DECISIONS.md entry.
SPONSORED_MIN_BASE_SCORE = Decimal("0.40")
SPONSORED_MAX_BOOST = Decimal("0.15")
SPONSORED_RANK_WINDOW = 10
SPONSORED_RANK_CAP = 2
_SCORE_QUANTUM = Decimal("0.0001")
_ONE = Decimal("1.0000")
_ZERO = Decimal("0.0000")


def effective_boost(
    is_sponsored: bool,
    sponsored_boost: Decimal | None,
    base_score: Decimal,
) -> Decimal:
    """Boost applied to ``final_score``; ``0.0000`` when ineligible.

    Fails safe: ``is_sponsored=False``, ``None``/non-finite/out-of-range
    boost values, or ``base_score`` below the approved threshold all
    contribute zero boost. Never raises on malformed input.
    """
    if not is_sponsored or sponsored_boost is None:
        return _ZERO
    try:
        boost = (
            sponsored_boost
            if isinstance(sponsored_boost, Decimal)
            else Decimal(str(sponsored_boost))
        )
    except (InvalidOperation, ValueError, TypeError):
        return _ZERO
    if not boost.is_finite() or boost < 0 or boost > SPONSORED_MAX_BOOST:
        return _ZERO
    if base_score < SPONSORED_MIN_BASE_SCORE:
        return _ZERO
    return boost.quantize(_SCORE_QUANTUM)


def final_score(
    base_score: Decimal,
    is_sponsored: bool,
    sponsored_boost: Decimal | None,
) -> Decimal:
    """``min(base_score + effective_boost(...), 1.0)``, quantized 4dp."""
    boosted = base_score + effective_boost(is_sponsored, sponsored_boost, base_score)
    return min(boosted, _ONE).quantize(_SCORE_QUANTUM)


@dataclass(frozen=True)
class RankEntry[T]:
    """One ranked item: sort keys plus an opaque payload."""

    job_id: int
    final_score: Decimal
    is_sponsored: bool
    item: T


def rank_with_sponsored_cap[T](entries: list[RankEntry[T]]) -> list[RankEntry[T]]:
    """Order by ``(-final_score, job_id)`` and enforce the sponsored cap.

    STRICT cap (approved remediation): at most ``SPONSORED_RANK_CAP``
    sponsored entries may appear in the first ``SPONSORED_RANK_WINDOW``
    positions of the RETURNED list — for any input size, including
    feeds smaller than the window.

    Deterministic: equal ``final_score`` ties break by ``job_id``
    ascending regardless of sponsorship. Sponsored entries beyond the
    cap are deferred to position ``WINDOW + 1`` onward, keeping their
    relative order. When fewer than ``WINDOW`` non-deferred entries
    exist, deferred sponsored entries cannot be placed beyond the
    window and are EXCLUDED from the returned ranking entirely — the
    cap is never violated to keep them visible.
    """
    ordered = sorted(entries, key=lambda e: (-e.final_score, e.job_id))
    out: list[RankEntry[T]] = []
    deferred: list[RankEntry[T]] = []
    sponsored_in_window = 0
    for entry in ordered:
        position = len(out) + 1
        if (
            entry.is_sponsored
            and position <= SPONSORED_RANK_WINDOW
            and sponsored_in_window >= SPONSORED_RANK_CAP
        ):
            deferred.append(entry)
            continue
        out.append(entry)
        if entry.is_sponsored and position <= SPONSORED_RANK_WINDOW:
            sponsored_in_window += 1
    if len(out) < SPONSORED_RANK_WINDOW:
        # The window cannot be filled with non-deferred entries, so
        # deferred sponsored entries would land inside the first
        # WINDOW positions. Strict cap: exclude them entirely.
        return out
    return out[:SPONSORED_RANK_WINDOW] + deferred + out[SPONSORED_RANK_WINDOW:]
