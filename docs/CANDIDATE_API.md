# MatchHire Candidate API — Phase 5A

Candidate-facing job discovery, match feed, match explanations, and the
application-click endpoint. All endpoints require authentication via the
existing JWT transport (`CookieOrBearerJWTAuthentication`): httpOnly
`mh_access` cookie for browsers, `Authorization: Bearer <token>` for
non-browser clients. The default DRF permission is `IsAuthenticated`;
no endpoint accepts a candidate id — identity is always `request.user`
resolved to `CandidateProfile`.

Base path: `/api/`

## Endpoints

### `GET /api/jobs/` — job discovery

Returns a page of eligible jobs. **Only `is_active=True` jobs are ever
returned.** Internal ingestion state (`job_hash`, `consecutive_misses`,
`last_seen_at`, `source`, `external_id`, `domain_keywords`,
`sponsored_boost`, `is_active`) is never exposed.

Query parameters (all optional; unknown parameters are ignored):

| Param | Semantics |
|---|---|
| `q` | Case-insensitive substring match on title, description, or requirements. Max 200 chars. |
| `company` | Case-insensitive substring match on company name. Max 200 chars. |
| `location` | Case-insensitive substring match on job location. Max 200 chars. |
| `remote_type` | Exact: `on-site`, `remote`, `hybrid`. Other values → 400. |
| `role_type` | Exact: `full-time`, `internship`, `contract`. Other values → 400. |
| `skills` | Comma-separated skill names/aliases (max 20 terms, 100 chars each). Resolved to canonical vocabulary names via the fixed skills dictionary; a job matches if it requires **any** resolved skill. Unresolvable terms yield an empty result, not an error. |
| `min_experience_years` | Non-negative decimal ≤ 99.99. Keeps jobs with no stated minimum (`experience_min_years IS NULL`) or a minimum ≤ the value. |
| `salary_min` | Non-negative decimal. Keeps jobs whose salary top (`salary_max`) is unknown or ≥ value. |
| `salary_max` | Non-negative decimal. Keeps jobs whose salary bottom (`salary_min`) is unknown or ≤ value. When both are given, `salary_min ≤ salary_max` is enforced (400 otherwise). Salary currency is not filtered — mixed-currency comparison is unreliable. |
| `page` | Positive integer, default 1. Out-of-range pages return an empty page. |
| `page_size` | Integer, default 20, clamped to [1, 50]. Non-numeric/invalid values fall back to 20. |

Ordering is fixed and deterministic: `posted_date` descending with
undated jobs last, `id` ascending as tie-break. Clients cannot choose
ordering in this phase.

Response:

```json
{
  "count": 123,
  "next": "/api/jobs/?page=2&page_size=20",
  "previous": null,
  "results": [
    {
      "id": 42,
      "title": "Backend Engineer",
      "company": "Acme Corp",
      "location": "Bangalore",
      "remote_type": "hybrid",
      "role_type": "full-time",
      "experience_min_years": 0.0,
      "experience_max_years": null,
      "salary_min": 300000.0,
      "salary_max": 500000.0,
      "salary_currency": "INR",
      "posted_date": "2025-06-01",
      "is_sponsored": false,
      "application_url": "https://company.example/apply/42"
    }
  ]
}
```

`application_url` always originates from ingested official source data;
clients cannot supply or overwrite it.

Caching: responses are stored under `jobs:list:{filter_hash}`
(`cache_service`) with the generation-snapshot protocol —
`jobs_list_generation_snapshot()` before the DB read,
`set_jobs_list_with_generation()` after. Job mutations bump
`jobs:list:gen` via `invalidate_job_caches()`, so deactivated or
changed jobs cannot be served stale beyond the documented bounded
window. Cache failures degrade to direct DB reads.

### `GET /api/jobs/{id}/` — job detail

Same eligibility rule (`is_active=True`); inactive or unknown ids are
404 (existence is not leaked). Returns the list payload plus
`description`, `requirements`, and `skills`
(`[{"name", "is_required"}]` from `JobSkill`).

### `POST /api/jobs/{id}/apply/` — record application click

SPEC Application Flow: records an `ApplicationClick` (candidate, job,
IP, user-agent) and returns the official `application_url`. Only active
jobs are appliable — inactive/unknown ids are 404 and record nothing.
Repeated clicks are allowed (SPEC permits them for analytics) and are
attributed per candidate. Rate-limited per user via the `job_apply`
throttle scope (default `30/hour`, env `JOB_APPLY_THROTTLE_RATE`).
GET/PUT/PATCH/DELETE are not allowed; the endpoint never modifies the
Job row. No click-tracking analytics beyond the `ApplicationClick`
record are implemented in this phase.

## Personalized match feed

### `GET /api/me/matches/` — ranked match feed

Returns the caller's persisted `MatchScore` ranking — **scores are
never recomputed in the request path**. Ordering is the existing
Gate-7 contract: `final_score` descending, `job_id` ascending
tie-break, with at most 2 sponsored entries inside the first 10
positions (strict cap; excess sponsored entries are deferred or, when
the window cannot be filled, excluded — identical to
`api.sponsorship.rank_with_sponsored_cap` and the
`top_match_scores` DB fallback).

Feed source: `match:{uid}:top50` cache when valid (generation +
score-epoch + matcher-identity fenced), otherwise the
`top_match_scores` DB fallback. Both paths are re-filtered on
`job__is_active` at read time, so inactive jobs cannot leak through a
stale cache payload or an undeleted `MatchScore` row. The feed is
bounded to the top 50 ranked matches; `page`/`page_size` paginate
within it (`page_size` ≤ 50, default 20).

Response envelope:

```json
{
  "status": "ready",
  "count": 57,
  "next": "/api/me/matches/?page=2&page_size=20",
  "previous": null,
  "results": [
    {
      "id": 42,
      "title": "Backend Engineer",
      "company": "Acme Corp",
      "location": "Bangalore",
      "remote_type": "hybrid",
      "role_type": "full-time",
      "posted_date": "2025-06-01",
      "is_sponsored": false,
      "match_percentage": 82.0,
      "application_url": "https://company.example/apply/42",
      "...": "remaining job summary fields"
    }
  ]
}
```

`status` is `"pending"` while the candidate's durable
`CandidateMatchWork` row is dirty (`generation > acked_generation`) —
i.e. matching inputs changed and the Phase 4.2 drain has not finished.
`"ready"` means the persisted scores reflect the latest completed run
(or no work is pending). Pending never triggers synchronous scoring;
results still show the last persisted scores.

`match_percentage` = `base_score × 100` rounded to 0.1 — the **organic**
relevance score only. The sponsored boost is never blended into it;
sponsorship is conveyed solely by `is_sponsored`.

### `GET /api/me/matches/{job_id}/` — match explanation

Returns the job detail payload plus a `match` object for the caller's
own persisted score. 404 for: no match, another candidate's match,
inactive job, unknown id — match existence is never leaked.

```json
{
  "id": 42,
  "title": "Backend Engineer",
  "...": "job detail fields",
  "match": {
    "formula": "match_score = 0.50 * skill_similarity + 0.30 * experience_match + 0.20 * keyword_overlap",
    "organic_score": 0.82,
    "match_percentage": 82.0,
    "components": [
      {"key": "skill_similarity", "label": "Skill similarity", "weight": 0.5, "value": 0.9, "available": true},
      {"key": "experience_match", "label": "Experience match", "weight": 0.3, "value": 0.7, "available": true},
      {"key": "keyword_overlap", "label": "Domain keyword overlap", "weight": 0.2, "value": null, "available": false}
    ],
    "sponsorship": {
      "is_sponsored": true,
      "boost": "0.10",
      "boost_applied": true
    },
    "computed_at": "2025-01-01T00:00:00+00:00"
  }
}
```

Explanation semantics (honest-by-construction):

- Component `value`s are the stored `MatchScore` columns verbatim —
  the API never recomputes, reweights, or infers them.
- `available: false` + `value: null` means the component was not
  computed for this match; nothing is fabricated to fill the gap.
- No claim is ever made that the candidate *possesses* a skill; only
  aggregate component scores are exposed. Proficiency is not inferred
  from skill names.
- `organic_score`/`match_percentage` is the pure relevance score.
  `sponsorship.boost` is the job's configured boost value (or null) and
  `boost_applied` is whether the Gate-7 eligibility rules
  (`base_score ≥ 0.40`, boost ∈ [0, 0.15]) actually applied it —
  computed via `api.sponsorship.effective_boost`, the same function the
  scorer uses. `final_score` is intentionally not displayed (SPEC:
  ranking score is for sorting, not display).
- Candidates cannot read or modify sponsorship controls; the fields
  above are read-only presentation.

## Security and isolation summary

- All endpoints: `IsAuthenticated` + `CookieOrBearerJWTAuthentication`.
- Candidate identity derives only from `request.user`; cross-candidate
  access is impossible by construction (no id parameter exists).
- Match detail returns an identical 404 for "no match", "inactive job",
  and "someone else's match".
- Serializers expose only whitelisted job/match fields; resume data,
  skill evidence, candidate profile fields, and operational metadata
  are never included.
- Query params are validated and bounded (length caps, decimal ranges,
  choice enums, term-count caps, page-size clamp).
- Apply clicks are rate-limited (`job_apply` scope) and attributed to
  the authenticated candidate only.
