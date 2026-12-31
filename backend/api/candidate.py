"""Shared candidate-profile helpers for API views."""

from typing import cast

from api import matching_work
from api.models import CandidateProfile, User


def get_or_create_profile(user: User) -> CandidateProfile:
    """Return the caller's CandidateProfile, creating it if absent.

    Every profile is matching work (Phase 4.2 invariant): a lazily
    created profile is marked dirty so the drain eventually scores it.
    """
    profile, created = CandidateProfile.objects.get_or_create(user=user)
    profile = cast(CandidateProfile, profile)
    if created:
        matching_work.mark_candidate_dirty(profile.pk)
    return profile
