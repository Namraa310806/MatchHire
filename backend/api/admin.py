from django.contrib import admin
from django.contrib.auth import get_permission_codename
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from . import cache_service, matching_work
from .models import (
    ApplicationClick,
    CandidateGitHubProfile,
    CandidateProfile,
    CandidateSkill,
    CandidateSkillEvidence,
    Company,
    FetchRun,
    IngestionSource,
    Job,
    JobSkill,
    MatchScore,
    Skill,
    User,
    WorkExperience,
)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    """Admin interface for User model."""

    list_display = (
        "email",
        "first_name",
        "last_name",
        "is_staff",
        "is_active",
        "date_joined",
    )
    list_filter = ("is_staff", "is_active", "date_joined")
    search_fields = ("email", "first_name", "last_name")
    ordering = ("email",)

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name")}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )


@admin.register(CandidateProfile)
class CandidateProfileAdmin(admin.ModelAdmin):
    """Admin interface for CandidateProfile model."""

    list_display = (
        "user",
        "location",
        "remote_preference",
        "total_experience_years",
        "created_at",
    )
    list_filter = ("remote_preference", "created_at")
    search_fields = ("user__email", "location")
    readonly_fields = ("created_at", "updated_at")

    # Fields the matching engine reads from the profile (see
    # api.matching_service.candidate_input_for). Edits to any other
    # field cannot change match scores, so they do not invalidate.
    _MATCHING_INPUT_FIELDS = frozenset(
        {"extracted_domain_keywords", "total_experience_years"}
    )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change:
            # New profile via admin: no match caches exist yet, but the
            # candidate must be scored — durable Phase 4.2 work mark.
            matching_work.mark_candidate_dirty(obj.pk)
            return
        if self._MATCHING_INPUT_FIELDS & set(getattr(form, "changed_data", ())):
            cache_service.invalidate_candidate_matches(obj.pk)
            # Durable Phase 4.2 trigger: matching inputs changed, so the
            # candidate's scores must be recomputed (autocommit path —
            # the mark commits immediately and dispatch is post-commit).
            matching_work.mark_candidate_dirty(obj.pk)

    def delete_model(self, request, obj):
        cache_service.invalidate_candidate_matches(obj.pk)
        super().delete_model(request, obj)


@admin.register(Skill)
class SkillAdmin(admin.ModelAdmin):
    """Admin interface for Skill model (read-only for canonical vocabulary)."""

    list_display = ("name", "category", "created_at")
    list_filter = ("category", "created_at")
    search_fields = ("name", "category")
    readonly_fields = ("name", "category", "created_at")

    def has_add_permission(self, request):
        """Prevent adding skills (canonical vocabulary)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing skills (canonical vocabulary)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting skills (canonical vocabulary)."""
        return False


@admin.register(CandidateSkill)
class CandidateSkillAdmin(admin.ModelAdmin):
    """Admin interface for CandidateSkill model (read-only).

    CandidateSkill rows must always have corresponding
    CandidateSkillEvidence (the evidence invariant enforced by
    ``api.evidence.link_skill``). Admin add/change/delete cannot
    maintain that invariant, so all mutations are denied here and
    skills must be managed through the evidence service layer.
    """

    list_display = ("candidate", "skill", "proficiency", "created_at")
    list_filter = ("proficiency", "created_at")
    search_fields = ("candidate__user__email", "skill__name")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CandidateSkillEvidence)
class CandidateSkillEvidenceAdmin(admin.ModelAdmin):
    """Admin interface for CandidateSkillEvidence (read-only provenance)."""

    list_display = ("candidate", "skill", "source", "updated_at")
    list_filter = ("source", "updated_at")
    search_fields = ("candidate__user__email", "skill__name")
    readonly_fields = (
        "candidate",
        "skill",
        "source",
        "detail",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CandidateGitHubProfile)
class CandidateGitHubProfileAdmin(admin.ModelAdmin):
    """Admin interface for CandidateGitHubProfile (read-only; API-managed)."""

    list_display = (
        "profile",
        "github_username",
        "github_user_id",
        "public_repo_count",
        "last_synced_at",
    )
    list_filter = ("last_synced_at",)
    search_fields = ("profile__user__email", "github_username")
    readonly_fields = (
        "profile",
        "github_user_id",
        "github_username",
        "github_login_raw",
        "github_name",
        "github_bio",
        "public_repo_count",
        "language_bytes",
        "sync_token",
        "active_sync_task_id",
        "connected_at",
        "last_synced_at",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WorkExperience)
class WorkExperienceAdmin(admin.ModelAdmin):
    """Admin interface for WorkExperience model."""

    list_display = ("candidate", "company_name", "role", "start_date", "end_date")
    list_filter = ("start_date", "end_date", "created_at")
    search_fields = ("candidate__user__email", "company_name", "role")
    readonly_fields = ("created_at", "updated_at")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # The matcher does not read WorkExperience rows directly (it
        # uses CandidateProfile.total_experience_years), but experience
        # edits are candidate-evidence changes: invalidate so caches
        # can never serve scores computed against a stale profile, and
        # mark durable matching work (conservative — consistent with
        # the Phase 4.1 invalidation decision).
        cache_service.invalidate_candidate_matches(obj.candidate_id)
        matching_work.mark_candidate_dirty(obj.candidate_id)

    def delete_model(self, request, obj):
        cache_service.invalidate_candidate_matches(obj.candidate_id)
        matching_work.mark_candidate_dirty(obj.candidate_id)
        super().delete_model(request, obj)


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    """Admin interface for Company model (read-only to prevent manual creation)."""

    list_display = ("name", "website", "is_active", "created_at")
    list_filter = ("is_active", "created_at")
    search_fields = ("name", "website")
    readonly_fields = (
        "name",
        "website",
        "description",
        "is_active",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        """Prevent adding companies (must go through source approval)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing companies (must go through source approval)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting companies (must go through source approval)."""
        return False


@admin.register(IngestionSource)
class IngestionSourceAdmin(admin.ModelAdmin):
    """Admin interface for IngestionSource model (read-only to prevent manual creation)."""

    list_display = (
        "company",
        "name",
        "source_type",
        "scraper_class",
        "is_active",
        "last_fetched_at",
        "last_fetch_status",
    )
    list_filter = ("source_type", "is_active", "last_fetch_status", "created_at")
    search_fields = ("company__name", "name", "base_url")
    readonly_fields = (
        "company",
        "name",
        "source_type",
        "base_url",
        "listing_url_pattern",
        "job_url_pattern",
        "scraper_class",
        "fetch_interval_hours",
        "stale_threshold",
        "is_active",
        "last_fetched_at",
        "last_fetch_status",
        "consecutive_failures",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        """Prevent adding sources (must go through source approval)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing sources (must go through source approval)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting sources (must go through source approval)."""
        return False


@admin.register(FetchRun)
class FetchRunAdmin(admin.ModelAdmin):
    """Admin interface for FetchRun model (read-only monitoring)."""

    list_display = (
        "source",
        "status",
        "started_at",
        "completed_at",
        "jobs_fetched",
        "jobs_parsed",
        "jobs_created",
        "jobs_updated",
    )
    list_filter = ("status", "started_at")
    search_fields = ("source__name", "celery_task_id")
    readonly_fields = (
        "source",
        "status",
        "started_at",
        "completed_at",
        "jobs_fetched",
        "jobs_parsed",
        "jobs_created",
        "jobs_updated",
        "jobs_skipped",
        "jobs_invalid",
        "error_message",
        "celery_task_id",
        "retry_count",
        "last_retry_at",
    )

    def has_add_permission(self, request):
        """Prevent manual fetch run creation (automated only)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing fetch runs (automated only)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting fetch runs (audit trail)."""
        return False


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    """Admin interface for Job model (read-only to prevent manual creation)."""

    list_display = (
        "title",
        "company",
        "source",
        "location",
        "is_active",
        "is_sponsored",
        "posted_date",
        "last_seen_at",
    )
    list_filter = (
        "is_active",
        "is_sponsored",
        "remote_type",
        "role_type",
        "posted_date",
    )
    search_fields = ("title", "company__name", "location", "external_id")
    readonly_fields = (
        "source",
        "company",
        "external_id",
        "title",
        "description",
        "requirements",
        "location",
        "remote_type",
        "role_type",
        "experience_min_years",
        "experience_max_years",
        "salary_min",
        "salary_max",
        "salary_currency",
        "application_url",
        "posted_date",
        "first_seen_at",
        "last_seen_at",
        "job_hash",
        "is_active",
        "consecutive_misses",
        "created_at",
        "updated_at",
    )
    # Gate 7: sponsorship fields are the ONLY editable Job fields —
    # "edited via admin or internal tooling, never by end users"
    # (playbook). Every ingestion/content field stays read-only, so the
    # ingestion-only job-creation invariant is preserved: admin can
    # change sponsorship metadata but can never create, delete, or
    # alter job content.
    _SPONSORSHIP_FIELDS = frozenset({"is_sponsored", "sponsored_boost"})

    def has_add_permission(self, request):
        """Prevent adding jobs (ingestion pipeline only)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Allow change view solely for the sponsorship fields.

        Requires the standard ``api.change_job`` model permission —
        staff status alone does not grant it (superusers pass via
        Django's permission model). All other fields remain in
        ``readonly_fields``, so the change form can only submit
        ``is_sponsored``/``sponsored_boost``.
        """
        opts = self.opts
        codename = get_permission_codename("change", opts)
        return request.user.has_perm(f"{opts.app_label}.{codename}")

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting jobs (ingestion pipeline only)."""
        return False

    def save_model(self, request, obj, form, change):
        """Invalidate job-derived caches when sponsorship changes.

        A sponsorship edit changes ``final_score`` for every candidate
        matched to this job, so the same job-side invalidation used by
        the ingestion pipeline runs after the save. MatchScore rows
        themselves refresh on each candidate's next ``compute_matches``
        run — identical semantics to job content updates.
        """
        super().save_model(request, obj, form, change)
        if change and self._SPONSORSHIP_FIELDS & set(form.changed_data):
            cache_service.invalidate_job_caches()
            # Sponsored fields are match-score inputs (final_score), so
            # the whole corpus needs recomputation — durable mark.
            matching_work.mark_job_corpus_dirty()


@admin.register(JobSkill)
class JobSkillAdmin(admin.ModelAdmin):
    """Admin interface for JobSkill model (read-only)."""

    list_display = ("job", "skill", "is_required", "created_at")
    list_filter = ("is_required", "created_at")
    search_fields = ("job__title", "skill__name")
    readonly_fields = ("job", "skill", "is_required", "created_at")

    def has_add_permission(self, request):
        """Prevent manual job-skill assignment (ingestion pipeline only)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing job-skill assignment (ingestion pipeline only)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting job-skill assignment (ingestion pipeline only)."""
        return False


@admin.register(MatchScore)
class MatchScoreAdmin(admin.ModelAdmin):
    """Admin interface for MatchScore model (read-only monitoring)."""

    list_display = ("candidate", "job", "base_score", "final_score", "computed_at")
    list_filter = ("computed_at", "updated_at")
    search_fields = ("candidate__user__email", "job__title")
    readonly_fields = (
        "candidate",
        "job",
        "base_score",
        "final_score",
        "skill_similarity",
        "experience_match",
        "keyword_overlap",
        "computed_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        """Prevent manual match score creation (automated only)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing match scores (automated only)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting match scores (automated only)."""
        return False


@admin.register(ApplicationClick)
class ApplicationClickAdmin(admin.ModelAdmin):
    """Admin interface for ApplicationClick model (read-only monitoring)."""

    list_display = ("candidate", "job", "clicked_at", "ip_address")
    list_filter = ("clicked_at",)
    search_fields = ("candidate__user__email", "job__title", "ip_address")
    readonly_fields = ("candidate", "job", "clicked_at", "ip_address", "user_agent")

    def has_add_permission(self, request):
        """Prevent manual application click creation (user action only)."""
        return False

    def has_change_permission(self, request, obj=None):
        """Prevent editing application clicks (audit trail)."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Prevent deleting application clicks (audit trail)."""
        return False
