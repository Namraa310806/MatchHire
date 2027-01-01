# MatchHire Technical Decisions

This document records significant technical decisions made during development.

## Phase 0: Project Foundation

### Dependency Management: uv
**Decision:** Use `uv` for dependency management instead of pip-tools.

**Rationale:**
- `uv` is significantly faster than pip-tools for dependency resolution and installation
- Modern tooling with better lock file support
- Built-in virtual environment management
- Active development and good community adoption

**Alternatives Considered:**
- pip-tools: Mature and widely used, but slower
- Poetry: Good for pure Python projects, but can be opinionated for Django projects

### Django Settings Split
**Decision:** Split settings into base, development, test, and production configurations.

**Rationale:**
- Clear separation of concerns
- Environment-specific configurations (DEBUG, database, security settings)
- Test settings can use eager mode for Celery and in-memory SQLite for speed
- Production settings enforce security best practices

### Celery Queues
**Decision:** Define three named queues: fetch_queue, parse_queue, match_queue.

**Rationale:**
- Separation of concerns for different task types
- Allows for dedicated workers per queue with different concurrency settings
- Better resource allocation and isolation

### Database: PostgreSQL 15
**Decision:** Use PostgreSQL 15 as the primary database.

**Rationale:**
- Robust relational database with strong ACID compliance
- Excellent support for JSONB and full-text search
- Required for production-grade applications
- Good Django ORM support

### Redis 7
**Decision:** Use Redis 7 for Celery broker and result backend.

**Rationale:**
- Fast in-memory data store
- Excellent Celery support
- Will also be used for caching in future phases
- Single Redis instance for both broker and cache (acknowledged risk: Redis outage affects both)

### Test Strategy
**Decision:** Use pytest with pytest-django, eager mode for Celery in tests.

**Rationale:**
- pytest provides better test discovery and fixtures than unittest
- pytest-django integrates well with Django
- Eager mode makes Celery tests synchronous and deterministic
- In-memory SQLite for faster test execution

### Python Version: 3.12
**Decision:** Use Python 3.12.

**Rationale:**
- Latest stable Python version with performance improvements
- Good library support
- Modern language features (type hints, pattern matching, etc.)

### Tooling
**Decision:** Use ruff for linting/formatting, mypy for type checking, pre-commit for git hooks.

**Rationale:**
- ruff is much faster than flake8/black combined
- mypy provides static type checking for better code quality
- pre-commit ensures code quality checks run before commits

## Phase 0: Specification Decisions

### Decision 1: Experience Matching
**Status:** Accepted

**Topic:** How required experience is interpreted when matching candidates to jobs.

**Final Decision:**
- Match score formula: `match_score = 0.50 * skill_similarity + 0.30 * experience_match + 0.20 * keyword_overlap`
- Job specifies zero years (required_yoe = 0): experience_match = 1.0 for any candidate experience; unknown candidate experience (user_yoe = null) = 1.0.
- Job requires positive minimum (required_yoe > 0): Formula `min(user_yoe / required_yoe, 1.0)` when user_yoe known and not null; candidate >= minimum = 1.0; candidate < minimum = partial credit; unknown candidate (user_yoe = null) = 0.0.
- Job specifies range (e.g., "0-2 years"): If range includes 0, treat as required_yoe = 0 (score = 1.0); if range excludes 0, use minimum value; overqualification not penalized (score = 1.0); unknown candidate (user_yoe = null) = 0.0 unless range includes 0.
- Experience missing from job: Treat as required_yoe = 0 (score = 1.0 for all); unknown candidate experience = 1.0.
- Division by zero protection: When required_yoe = 0, experience_match = 1.0 (no division performed); when user_yoe is null, experience_match = 0.0 unless required_yoe = 0.
- No hard cutoff; partial credit preserved in all cases.
- Examples: Job requires 0 years, candidate has 0 years → 1.0; Job requires 2 years, candidate has 1 year → 0.5; Job requires 2 years, candidate has null years → 0.0.

**Reasoning:**
- Fixed weights (50/30/20) from Playbook provide clear, reproducible scoring.
- Explicit zero handling prevents division by zero (most fresher roles).
- Partial credit preserves matching signal even when requirements aren't fully met.
- Distinguishing explicit zero from unknown is important for fresher targeting.

**Alternatives Considered:**
- Hard eligibility rules (disqualify if experience doesn't match): Rejected as too rigid for MVP.
- Ignore experience entirely: Rejected as it's an important matching signal.
- Dynamic weights: Rejected as they would require tuning with real data.

**Consequences:**
- Matching logic must distinguish NULL from 0 in experience fields.
- Experience_match always in [0.0, 1.0].
- Tests must cover all combinations of job requirements and candidate experience.

**Unresolved:**
- None for MVP.

---

### Decision 2: Base Match Score vs. Sponsored Boost
**Status:** Proposed (threshold requires approval)

**Topic:** Definition of base match score, its range, and how sponsored placement affects final ranking.

**Final Decision:**
- Score units: Store match scores as floats in [0.0, 1.0] internally; convert to percentages only at API boundary.
- Base match score: Range 0.0 to 1.0; represents pure relevance from TF-IDF and matching rules.
- Sponsored boost: Separate from relevance; applied to final ranking only; does not affect base score.
- Boost range: Configurable 0.0 to 0.15 (maximum boost from Playbook).
- Boost threshold: Applies only when base score exceeds threshold (proposed: > 0.40, requires approval).
- Final score: base_score + boost (capped at 1.0).
- Ranking: Compute base relevance for all jobs; apply sponsored boost to final score; sort by final score.
- Transparency: Sponsored jobs clearly marked in UI with is_sponsored flag; base relevance score displayed separately as match percentage; final ranking score used for sorting, not displayed.
- Tie handling: Jobs with same final score sorted by posted date (newest first); sponsored ties sorted by tier, then base score, then date.
- Invariants: Sponsorship cannot fabricate a better relevance score; base score remains true to compatibility; boost cannot create matches below threshold.

**Reasoning:**
- Separating relevance from monetization preserves candidate trust.
- Fixed boost range (0.0-0.15) from Playbook provides clear boundaries.
- Threshold ensures boost only applies to reasonably relevant matches.
- Original relevance score available for evaluation prevents hidden manipulation.
- Clear sponsorship labeling maintains transparency.

**Alternatives Considered:**
- Sponsored jobs modify base score directly: Rejected as it would misrepresent compatibility.
- No sponsored jobs in MVP: Rejected as monetization is planned.
- Sponsored jobs shown in separate section: Rejected as it reduces visibility.
- Boost without threshold: Rejected as it would boost irrelevant jobs.

**Consequences:**
- MatchScore table must store both base_score and final_score.
- Job table needs is_sponsored and sponsored_boost fields.
- Frontend must display both scores and sponsorship labels.
- Ranking query must use final_score for sorting.
- API must format base_score as percentage for display.

**Unresolved:**
- Base score threshold for boost application (proposed: > 0.40, requires approval).

---

### Decision 3: TF-IDF Vocabulary and Vector Versioning
**Status:** Accepted

**Topic:** How TF-IDF vocabulary/vectorizer is created, persisted, loaded, and versioned.

**Final Decision:**
- Strategy: Fixed vocabulary (not versioned vectors).
- Vocabulary source: Fixed skills dictionary with 500+ terms (canonical names + aliases); vocabulary must be created and populated during Phase 1 setup (not claiming to already exist).
- Initial vocabulary creation: Create skills dictionary with 500+ terms (canonical names + aliases); build TF-IDF vectorizer using scikit-learn; include unigrams from dictionary; remove English stopwords; no lemmatization or stemming (rely on dictionary aliases).
- Persistence: Vectorizer saved as pickle/joblib; stored in local filesystem (or S3 in production); no versioning needed (fixed vocabulary).
- Loading: At startup, load the vectorizer with fixed vocabulary; no fallback mechanism (vocabulary is stable); if vectorizer fails to load, system fails fast.
- Vector computation: Job vectors precomputed at ingestion time using fixed vocabulary; user vectors computed on profile change using same fixed vocabulary; compatibility guaranteed; no stale vector detection needed.
- Vocabulary updates (future): Vocabulary changes require explicit migration; process: update skills dictionary → recompute all job vectors → recompute all user vectors; not automated in MVP; manual migration with downtime.
- Model-score association: MatchScore table does NOT need vectorizer_version field (fixed vocabulary); scores remain valid indefinitely; no re-matching on vocabulary changes (vocabulary doesn't change).
- Sentence-transformer integration: Deferred to later enhancement phase; not in MVP.

**Reasoning:**
- Precomputed job vectors never go stale with a fixed vocabulary.
- Simpler architecture: no version management, no re-matching needed.
- Vocabulary derived from the 500+ term skills dictionary (shared with resume extraction).
- Ensures compatibility between job vectors and user vectors over time.
- Eliminates complexity of vector staleness detection and regeneration.

**Alternatives Considered and Rejected:**
- Versioned vectors: Rejected for MVP due to complexity (stale detection, re-matching, compatibility management).
- Dynamic vocabulary: Rejected as it would make precomputed job vectors stale.

**Consequences:**
- Skills dictionary is critical; changes require migration.
- Vocabulary cannot evolve automatically.
- Simpler architecture for MVP.
- Post-MVP may need versioned vectors if vocabulary volatility is high.

**Unresolved:**
- None for MVP.

**Candidate Skill Input Experience:**
- Candidates enter skills as free-text for flexibility
- System normalizes to canonical names from fixed vocabulary via aliases (e.g., "js" → "JavaScript")
- Unknown skills are logged but excluded from TF-IDF matching (no dynamic vocabulary expansion)
- Duplicate skills after normalization are removed
- This distinction between candidate input and internal representation is explicit across all documentation

---

### Decision 4: Job Lifecycle and Staleness
**Status:** Accepted

**Topic:** Lifecycle of an ingested job, including first ingestion, refreshes, staleness, closure, and reactivation.

**Final Decision:**
- Lifecycle states: Active (is_active=True), Inactive (is_active=False), Archived (optional, for audit).
- First ingestion: New job → Active (is_active=True, immediately visible).
- Subsequent refreshes: Job found with same ID → update content, remain Active, update last_seen_at; job found with different content → update content, remain Active, update last_seen_at, update job_hash; job missing from source during SUCCESSFUL fetch → increment consecutive_misses counter.
- Deactivation rule: Job becomes inactive (is_active=False) after N consecutive SUCCESSFUL fetches in which the job is absent; failed or partial fetch runs MUST NOT count as evidence of disappearance; default threshold N=3 (configurable per source).
- Failed fetch handling: Failed fetch (source unreachable, network error, 5xx, timeout) does NOT increment consecutive_misses; partial fetch (some jobs fetched, others failed) does NOT increment consecutive_misses for missing jobs; only a successful fetch where the job is absent counts as evidence of disappearance.
- Safety valve: If a single run would deactivate more than X% of a company's jobs, skip deactivation and raise an alert; proposed X=20% (EXPLICITLY UNRESOLVED - requires approval); prevents mass closure due to scraper bugs or source changes.
- Reactivation: Inactive job reappears in source → transition back to Active (is_active=True); reset consecutive_misses to 0; requires source ID match; should be rare (manual review recommended).
- apply_url behavior: For Active jobs, apply link is live and redirects to company's application URL; for Inactive jobs, apply link is disabled; API returns error for apply endpoint; lightweight periodic HEAD/GET check on apply_url sample (optional, not in MVP).
- Cache invalidation: When job becomes inactive, invalidate cached match scores for this job; when job reactivates, trigger re-matching for affected candidates; when job content changes, invalidate cached match scores for this job.

**Reasoning:**
- Immediate hiding of stale jobs prevents candidates from applying to closed positions.
- Threshold of 3 consecutive misses balances responsiveness with false-positive avoidance.
- Distinguishing source failure from job disappearance prevents premature closure.
- Safety valve prevents mass closure due to scraper bugs.

**Alternatives Considered:**
- Keep stale jobs visible until closed: Rejected as it wastes candidate effort.
- Immediate closure on first miss: Rejected as too aggressive (temporary glitches).
- No reactivation allowed: Rejected as it would lose valid job data.

**Consequences:**
- Job.is_active field (boolean, not status enum).
- Job.consecutive_misses counter.
- Job.last_seen_at timestamp for staleness detection.
- Job.job_hash for content change detection.
- IngestionSource.stale_threshold configurable per source.
- Celery task for periodic staleness detection.

**Unresolved:**
- Safety valve percentage X (proposed: 20%, EXPLICITLY UNRESOLVED - requires approval).

---

### Decision 5: Stable Source Identity vs. Content Hash
**Status:** Accepted

**Topic:** Distinction between stable external identifier and content hash for job identity and deduplication.

**Final Decision:**
- Stable source identity: Each job must have stable identifier from source (job ID, slug, or URL); source ID + external ID uniquely identifies a job; if source provides no ID, use URL as fallback; if neither available, use content hash as last resort (higher false-positive risk).
- Content hash: Used to detect changes in job content; not used as primary identity; content changes trigger job updates, not duplicate creation.
- job_hash definition: Computed from normalized fields (title, description, location, required_skills, required_yoe); normalization: lowercase, trim whitespace, normalize HTML entities; used for content-change detection, not as primary identity; hash algorithm: SHA-256 (standard, collision-resistant); stored in Job.job_hash field.
- Content change handling: When job's content changes but source ID is the same, UPDATE existing row; update: title, description, location, required_skills, required_yoe, job_hash, last_seen_at; do NOT create a new row; invalidate cached match scores for this job; trigger re-matching for affected candidates.
- Identity and deduplication: Primary identity = source + external_id (if available); fallback identity = application_url (if no external ID); last resort = content hash (manual review required); content changes update existing job, do not create duplicates; URL changes without ID change = treat as same job if content similar; ID changes without URL change = treat as potential duplicate, manual review.
- Identity failures: If identity cannot be established reliably, mark job for manual review; do not create duplicate jobs due to identity ambiguity.

**Reasoning:**
- Stable source IDs are the most reliable identity mechanism.
- Content hash alone is insufficient (content updates would create duplicates).
- Fallback hierarchy balances reliability with coverage.
- SHA-256 is standard and collision-resistant.

**Alternatives Considered:**
- Content hash as primary identity: Rejected as it treats content updates as new jobs.
- URL as primary identity: Rejected as URLs can change without job identity changing.
- Reject jobs without stable IDs: Rejected as it would limit source coverage.

**Consequences:**
- Job.external_id field (nullable).
- Job.application_url field (not null, used as fallback).
- Job.job_hash field for change detection.
- Unique constraint on (source, external_id) where external_id is not null.
- Application logic for identity resolution hierarchy.
- Manual review queue for ambiguous identities.

**Unresolved:**
- Threshold for content similarity when treating as same job (if needed).

---

### Decision 6: Celery Queues and Concurrency
**Status:** Accepted

**Topic:** Task categories, retry behavior, idempotency requirements, and concurrency boundaries.

**Final Decision:**
- Named queues: fetch_queue, parse_queue, match_queue (already configured in base.py).
- Task categories: Fetch tasks → fetch_queue; Parse tasks → parse_queue; Match tasks → match_queue.
- Authoritative concurrency table (proposed for production):
  - fetch_queue: 2 workers (lower concurrency to respect rate limits)
  - parse_queue: 4 workers (higher concurrency for CPU-bound parsing)
  - match_queue: 3 workers (balanced for batch scoring operations)
- Existing documentation reference: Some docs reference fetch_queue=5, parse_queue=3, match_queue=3 (inconsistent with proposed 2/4/3).
- Current Phase 0 configuration: base.py defines queue names but NOT concurrency values; Docker Compose worker command has no concurrency specified; concurrency to be added in Phase 2.
- Retry behavior: Transient failures (network, rate limits) → retry with exponential backoff; persistent failures (malformed data, 404) → log, alert, no retry; max retries: 3 for transient errors.
- Idempotency: All tasks must be idempotent; use task IDs or deduplication keys to prevent duplicate execution; FetchRun.celery_task_id for correlation.
- Overlapping scheduled fetches: Use Celery Beat with unique task names or locks to prevent overlapping; FetchRun.status prevents concurrent fetches for same source.
- Worker retries: Use Celery's autoretry_for with exponential backoff; idempotent task implementation prevents double effects.

**Reasoning:**
- Queue separation allows resource allocation and isolation.
- Idempotency prevents duplicate jobs or inconsistent state.
- Concurrency boundaries prevent source rate limit violations.
- Proposed 2/4/3 aligns with rate limit considerations (fetch_queue) and CPU-bound nature (parse_queue).
- Existing documentation inconsistencies (5/3/3) noted but not adopted.

**Alternatives Considered:**
- Single queue for all tasks: Rejected as it prevents resource optimization.
- No idempotency (rely on locks): Rejected as it's error-prone.
- No retry on failures: Rejected as transient failures are common.
- Using existing 5/3/3 configuration: Rejected as it doesn't align with rate limit and CPU-bound considerations.

**Consequences:**
- Celery configuration already in place (base.py) for queue names.
- Task implementation must include idempotency checks.
- FetchRun table for tracking and deduplication.
- Beat schedule with unique task names.
- Concurrency settings (2/4/3) are proposed targets; to be implemented in Phase 2 worker configuration.
- Current Phase 0 has no concurrency values configured (to be added later).

**Unresolved:**
- None for MVP (proposed concurrency: fetch_queue=2, parse_queue=4, match_queue=3).

---

### Decision 7: Scraping Source Legitimacy and Access Rules
**Status:** Proposed (requires legal/policy review)

**Topic:** Source approval policy for company career pages and permitted job sources.

**Proposed Resolution:**
- Source approval policy: Jobs ingested ONLY from approved, automated sources; no publicly accessible page is automatically permitted.
- Source types: Official company career pages; company ATS (where accessible without authentication); government job portals (future); approved aggregator APIs (future).
- Source requirements: Must be publicly accessible without authentication; must respect robots.txt and rate limits; must not require CAPTCHA solving or bypassing anti-bot protections; must not violate terms of service; legal review required for gray-area sources.
- Approval process: Sources proposed based on company list; legal/policy review for terms and access restrictions; technical feasibility assessment (scrapability, rate limits); approved sources added to configuration.
- Access rules: Respect robots.txt directives; observe rate limits (default: 1 request per second, configurable); identify with user agent; no authentication or paywall bypass; no CAPTCHA solving; stop on 429 (rate limit) with exponential backoff.
- Source-specific failure handling: 429 → backoff and retry; 403 → pause and alert (may be blocked); 404 → job closed; 5xx → retry with backoff; persistent failures → pause source and alert.

**Reasoning:**
- Legal compliance is critical for a production platform.
- Respecting robots.txt and rate limits is ethical and practical.
- Explicit approval process prevents unauthorized scraping.

**Alternatives Considered:**
- Scrape all publicly accessible pages: Rejected as it violates terms and risks legal issues.
- Ignore robots.txt: Rejected as unethical and may lead to blocking.
- Bypass authentication: Rejected as it violates terms and may be illegal.

**Consequences:**
- IngestionSource.is_active flag for source approval.
- Legal review process required before adding sources.
- Application-level rate limiting per source.
- Robots.txt parser and compliance checker.
- Alerting for access violations (403, CAPTCHA detection).

**Unresolved:**
- Default rate limit values (to be tuned per source).
- Legal review process ownership (who approves sources).
- Handling of sources with ambiguous terms (gray areas).
- Whether to use paid scraping services for difficult sources.

---

### Decision 8: Cookie Authentication and CSRF
**Status:** Accepted

**Topic:** Authentication model and security expectations for browser-based requests.

**Final Decision:**
- Authentication model: Email + password registration; primary transport: httpOnly, Secure, SameSite cookies for browser clients; token format: JWT (access token + refresh token); access token: 15 minute expiration; refresh token: 7 day expiration with rotation; tokens delivered in cookies, never in JSON body for browser clients; password reset via email (MVP may defer).
- Bearer authentication: Allowed only for non-browser clients (mobile apps, CLI tools, API integrations); Bearer token in `Authorization: Bearer <token>` header; same JWT tokens, different transport; browser clients MUST use cookie-based auth only.
- No recruiter accounts: Recruiter authentication not in MVP; no company dashboard access; no job creation endpoints.
- Session/cookie security: Secure, HttpOnly cookies in production; SameSite=Strict or Lax (proposed: Lax for better UX, requires approval); CSRF protection enabled for all state-changing cookie-authenticated requests; session timeout TBD (proposed: 7 days inactivity, requires approval).
- CSRF protection: Enabled for all POST/PUT/DELETE endpoints using cookie authentication; CSRF token must be included in request headers or body; Bearer authentication (non-browser clients) bypasses CSRF; frontend must include CSRF token for all state-changing requests; Django's built-in CSRF middleware handles validation.
- CORS boundaries: Frontend origin whitelisted in production; local development: allow localhost; no wildcard CORS in production.
- Token authentication: Django SimpleJWT chosen for JWT implementation; access token: 15 minute expiration; refresh token: 7 day expiration; refresh token rotation with blacklist after use; token revocation on logout (blacklist refresh token); password change revokes all refresh tokens.

**Reasoning:**
- httpOnly cookies are primary for browser security (Playbook requirement).
- JWT with SimpleJWT provides standard token management.
- Bearer auth restricted to non-browser clients (security boundary).
- CSRF protection essential for cookie-based auth.
- Lax SameSite proposed for better UX (needs approval).

**Alternatives Considered:**
- Token-only authentication: Rejected as CSRF protection is still needed for web UI.
- No CSRF protection: Rejected as it's a security vulnerability.
- Wildcard CORS: Rejected as it's insecure.
- DRF TokenAuthentication instead of JWT: Rejected as JWT is more flexible for mobile apps.

**Consequences:**
- Django's built-in CSRF middleware (already configured).
- Django SimpleJWT for JWT implementation.
- DRF authentication classes (to be configured).
- CORS middleware (django-cors-headers likely needed).
- Secure cookie settings in production settings.
- Session configuration (timeout, backend).

**Unresolved:**
- SameSite cookie policy (proposed: Lax, requires approval).
- Session timeout duration (proposed: 7 days, requires approval).

---

### Decision 9: Resume Consent, Retention, and Deletion
**Status:** Proposed (retention policies explicitly unresolved - requires legal review)

**Topic:** Purpose of resume data, consent model, retention policy, and deletion behavior.

**Proposed Resolution:**
- Resume purpose: Future skill extraction and profile enrichment; matching improvement (if resume parsing implemented); candidate's own reference.
- Not permitted: Sharing with third parties without consent; using for non-matching purposes; storing longer than retention period without justification.
- Consent model: Explicit consent required at upload; clear disclosure of purpose (matching, profile enrichment); option to withdraw consent; consent recorded with timestamp.
- Consent withdrawal: Candidate can delete resume at any time; profile data extracted from resume is retained (unless explicitly deleted); matching scores derived from resume may need recalculation (TBD).
- Retention policy (explicitly unresolved - awaiting legal review): Resume retention period EXPLICITLY UNRESOLVED (1 year is a proposal, not approved); extracted profile data retention EXPLICITLY UNRESOLVED (until account deletion is a proposal); operational records (application clicks) retention period EXPLICITLY UNRESOLVED.
- **Important:** All retention periods are proposals, not established requirements. Do not claim automatic deletion of parsed data, caches, or derived records unless that behavior is specified and later implemented.
- Deletion propagation: Account deletion → resume file deleted; resume deletion → file removed, profile data remains; profile deletion → all personal data removed, anonymized analytics retained.
- Data minimization: Store only what is necessary for matching; resume content not displayed to other users; extracted data used only for matching; no PII exposed in logs.

**Reasoning:**
- Explicit consent is required by data protection regulations.
- Clear retention limits prevent indefinite data storage.
- Separation of resume file from extracted data allows flexible deletion.
- One-year period is a proposal requiring legal approval.

**Alternatives Considered:**
- Implied consent by upload: Rejected as it may not comply with regulations.
- Indefinite retention: Rejected as it violates data minimization.
- Delete extracted profile data with resume: Rejected as it degrades matching quality.
- Automatic deletion of all derived data: Rejected as not specified in requirements.

**Consequences:**
- CandidateProfile.resume_consent_given field.
- CandidateProfile.resume_uploaded_at timestamp.
- Background job for resume deletion after retention period.
- Anonymization pipeline for analytics data.
- Logging practices to avoid PII exposure.

**Unresolved (Explicitly Awaiting Legal Review):**
- Legal retention period for resume files (1 year is a proposal, EXPLICITLY UNRESOLVED).
- Retention period for extracted profile data (until account deletion is a proposal, EXPLICITLY UNRESOLVED).
- Application click retention period for analytics (EXPLICITLY UNRESOLVED).
- Whether to recalculate match scores after resume deletion (EXPLICITLY UNRESOLVED).
- Legal requirements for anonymization (GDPR, India DPDP Act) (EXPLICITLY UNRESOLVED).
- Whether parsed data, caches, or derived records are automatically deleted (not specified, EXPLICITLY UNRESOLVED).

---

### Decision 10: Initial Company and Source List
**Status:** Pending (not a blocker for Phase 1 core data model)

**Topic:** How initial set of companies and career-page sources will be selected, reviewed, approved, and maintained.

**Current Status:**
- No finalized list of companies or sources exists in the repository.
- Source material does not provide a verified list of companies.
- The complete original company list from the MatchHire documentation is NOT represented as approved sources.
- Source approval is a pending task requiring research, legal review, and verification.

**Original Company List (Pending Source-Review Task):**
The following companies are candidates for source review but are NOT approved:
- Google
- Microsoft
- Amazon
- Infosys
- TCS
- Wipro
- Qualcomm
- Samsung
- Flipkart
- Swiggy
- Zomato
- Razorpay

**Important:** Listing a company as a candidate source does NOT authorize ingestion. Each source requires its own technical and legal/policy review before activation.

**Proposed Approach:**
- Selection criteria: Companies with strong presence in Tier-2/3 cities; companies with accessible career pages; companies with high volume of fresher hiring; diverse industry representation.
- Approval process: Legal review of source terms; technical feasibility assessment; rate limit evaluation; pilot testing before full ingestion.
- Maintenance: Regular review of source performance; removal of sources that become unavailable; addition of new sources based on candidate demand.
- Per-source documentation: fetch method (public JSON API / HTML / JS-rendered), verification status, terms/robots review flag.
- **Important:** No source is marked as approved until the source-review task is completed; sources are candidates for approval, not pre-approved.

**Phase 1 Dependencies:**
- Core data model implementation (Company, IngestionSource, Job models) does NOT require a finalized company list.
- Phase 1 can implement models, migrations, and ingestion pipeline with test/dummy sources.
- Real source-specific ingestion requires approved sources before activation.
- Source approval is a requirement before any source is activated, not before data model implementation.

**Reasoning:**
- Cannot fabricate company partnerships or source approvals.
- Legal and technical review is required before scraping.
- Pilot testing validates scrapability before full deployment.
- Separating data model implementation from source approval allows iterative development.
- Original company list must be reviewed and verified before any source is activated.

**Alternatives Considered:**
- Seed with placeholder companies: Rejected as it would require replacement later.
- Start with no sources: Rejected as it prevents testing and validation.
- Auto-discover sources: Rejected as it violates approval policy.
- Mark sources as approved without review: Rejected as it violates legal and technical requirements.

**Consequences:**
- Company and IngestionSource tables will be empty initially.
- Seed script required for initial approved sources (after source-review task completes).
- Documentation of selection criteria in DECISIONS.md.
- Source approval workflow (manual process).
- Phase 1 can proceed with test sources; real ingestion awaits approval.
- **Pending task:** Complete source-review task to select, verify, and approve initial companies.

**Unresolved:**
- Actual list of initial companies and sources (pending source-review task).
- Ownership of source selection and approval process.
- Criteria for "Tier-2/3 presence" (geographic definition).
- Legal review ownership and timeline.
- Per-source fetch method and verification status (to be documented for each source after review).

---

### Decision 11: Free-Tier Quota Semantics
**Status:** Proposed (explicitly unresolved items require approval)

**Topic:** Meaning of free-tier quota, counting rules, reset period, and behavior on exhaustion.

**Final Decision:**
- Quota definition: Unit = number of matched jobs viewed per day (NOT application clicks).
- Reset period: daily (reset timezone EXPLICITLY UNRESOLVED - awaiting approval).
- Boundary: per user account.
- What counts as one match: Viewing a job in the matched feed counts toward quota; repeated views of the same job: counting rule EXPLICITLY UNRESOLVED (requires approval); failed requests or errors do not count; concurrent requests: use atomic counter to avoid double-counting.
- Quota exhaustion: When quota exhausted: block new match views; display upgrade prompt; allow viewing non-matched jobs (if applicable); upgrade to paid tier resets quota.
- Free-tier limits (explicitly unresolved - awaiting approval): Exact daily match limit EXPLICITLY UNRESOLVED (requires approval); reset timezone EXPLICITLY UNRESOLVED (requires approval); repeat-view rule EXPLICITLY UNRESOLVED (requires approval); basic matching (already included).
- Quota enforcement: Atomic counter in Redis with DB fallback; rate limiting at application level; consistent across retries and concurrent requests.

**Reasoning:**
- Daily match counter from Playbook (not monthly application clicks).
- Match views are the meaningful action to count (not applications).
- Daily reset is simple and predictable (timezone TBD).
- Atomic counting prevents quota evasion via concurrent requests.
- Exact values intentionally left unresolved for stakeholder approval.

**Alternatives Considered:**
- Count application clicks instead of match views: Rejected (Playbook specifies match counter).
- Rolling 30-day window: Rejected as it's more complex to implement.
- No quota enforcement: Rejected as it prevents monetization.

**Consequences:**
- Subscription table (deferred to paid tier implementation).
- Match view tracking (not application clicks).
- Atomic counter for quota usage.
- Middleware or service layer for quota enforcement.
- Rate limiting at application level.

**Unresolved (Explicitly Awaiting Approval):**
- Exact daily match limit (number).
- Reset timezone (UTC, IST, or user's timezone).
- Whether to count repeated views of same job per day (yes/no with deduplication rule).

---

## Summary of Decision Status

**Accepted:**
- Decision 1: Experience Matching
- Decision 3: TF-IDF Vocabulary and Vector Versioning (Fixed Vocabulary)
- Decision 4: Job Lifecycle and Staleness
- Decision 5: Stable Source Identity vs. Content Hash
- Decision 6: Celery Queues and Concurrency
- Decision 8: Cookie Authentication and CSRF

**Proposed (requires approval):**
- Decision 2: Base Match Score vs. Sponsored Boost (threshold requires approval)
- Decision 7: Scraping Source Legitimacy and Access Rules (requires legal review)
- Decision 9: Resume Consent, Retention, and Deletion (requires legal review)
- Decision 10: Initial Company and Source List (not a blocker for Phase 1)
- Decision 11: Free-Tier Quota Semantics (limit and timezone require approval)

---

## Phase 1 Scope Discrepancy (Unresolved)

**Issue:** Disagreement between approved Phase 1 scope and `docs/DB_SCHEMA.md` migration strategy.

**Approved Phase 1 Scope (from implementation prompt):**
- Includes 12 entities: User, CandidateProfile, Skill, CandidateSkill, WorkExperience, Company, IngestionSource, FetchRun, Job, JobSkill, MatchScore, ApplicationClick
- Explicitly excludes Subscription (deferred to Phase 3)

**DB_SCHEMA.md Migration Strategy (lines 726-738):**
- Phase 1: User, CandidateProfile, Skill, CandidateSkill, WorkExperience, Company, IngestionSource, FetchRun, Job, JobSkill (10 entities)
- Phase 2: MatchScore, ApplicationClick (2 entities)
- Phase 3: Subscription (future)

**Resolution Action Taken:**
- Implemented all 12 approved entities in Phase 1, including MatchScore and ApplicationClick
- Excluded Subscription as specified (deferred to Phase 3)
- This discrepancy remains unresolved and requires stakeholder decision

**Status:** Resolved - DB_SCHEMA.md migration strategy updated to reflect approved Phase 1 scope (12 entities including MatchScore and ApplicationClick).

---

## Phase 2A: Job Ingestion Pipeline Foundation

### Scraper Configuration Location
**Status:** Implemented

**Topic:** Where to store scraper class configuration.

**Final Decision:**
- Added `scraper_class` field (CharField, nullable, max_length=255) to `IngestionSource` model
- Scraper configuration lives at the source level, not company level
- This is appropriate because a company may have multiple sources (career page, ATS, API) with different scrapers
- Migration 0005_ingestionsource_scraper_class added the field

**Rationale:**
- Source-specific metadata belongs at the source level
- A company may have multiple sources requiring different scrapers
- Aligns with existing model structure where source-specific configuration lives

**Alternatives Considered:**
- Add to Company model: Rejected as a company may have multiple sources with different scrapers
- Separate configuration table: Rejected as overengineering for this phase

**Consequences:**
- New migration required and created
- Admin interface updated to include scraper_class in readonly fields
- Tests updated to include scraper_class in test fixtures

---

### Schema Field Nullability Adjustment
**Status:** Implemented

**Topic:** Adjusting Job model field nullability for optional fields.

**Final Decision:**
- Changed Job model fields to allow NULL: `requirements`, `location`, `remote_type`, `role_type`
- Previous definition used `blank=True` but not `null=True` for these fields
- Updated to `blank=True, null=True` to properly represent optional fields

**Rationale:**
- These fields are truly optional per the specification
- `blank=True` only affects form validation, not database constraints
- `null=True` allows database-level representation of missing values
- Prevents NOT NULL constraint failures during ingestion

**Alternatives Considered:**
- Keep as blank-only: Rejected as it causes NOT NULL constraint failures
- Use empty strings: Rejected as it conflates "not provided" with "explicitly empty"

**Consequences:**
- Migration 0006_alter_job_location_alter_job_remote_type_and_more created
- Ingestion pipeline updated to convert None to empty string for requirements before save
- Existing tests updated to use jobskill_set instead of skills accessor

---

### Scraper Registry Implementation
**Status:** Implemented

**Topic:** How to load and validate scraper classes.

**Final Decision:**
- Implemented `_ALLOWED_SCRAPERS` registry mapping class names to (module_path, class_name) tuples
- `load_scraper(scraper_class)` validates against registry before loading
- Registry stored as module-level dictionary for security (no arbitrary imports)
- Registry initialized with only FakeScraper for tests
- `register_scraper()` function provided for future real scraper registration

**Rationale:**
- Explicit whitelist prevents unsafe arbitrary imports
- Tuple format (module, class) clearer than full dotted path for class

---

## Phase 2B: First Real Company Scrapers

### Source Selection for Phase 2B
**Status:** Implemented

**Topic:** Selection of first real company job sources for Phase 2B implementation.

**Final Decision:**
- Selected 2 real company sources with publicly accessible JSON APIs
- Source 1: Stripe (Greenhouse ATS) - `https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true`
- Source 2: Spotify (Lever ATS) - `https://api.lever.co/v0/postings/spotify?mode=json`
- Third source deferred (2 sources is sufficient for Phase 2B per specification)

---

## Phase 2C: Reliable Automated Ingestion with Celery

### FetchRun Lifecycle States
**Status:** Implemented

**Topic:** Lifecycle states and counters for FetchRun to track ingestion execution.

**Final Decision:**
- Enhanced FetchRun model with proper lifecycle states: pending, running, succeeded, partially_succeeded, failed
- Added counters: jobs_fetched, jobs_parsed, jobs_created, jobs_updated, jobs_skipped, jobs_invalid
- Added retry tracking: retry_count, last_retry_at
- Removed obsolete fields: jobs_stale, jobs_closed (not used in Phase 2C)
- Added indexes: (source, started_at), (status, started_at) for efficient querying
- Terminal states (succeeded, partially_succeeded, failed) always set completed_at timestamp
- Error information stored in error_message field

**Rationale:**
- Clear lifecycle states enable monitoring and debugging
- Counters provide visibility into ingestion pipeline performance
- Retry tracking supports reliability improvements
- Indexes support operational queries (recent runs, failed runs per source)

**Alternatives Considered:**
- Keep original minimal FetchRun: Rejected as insufficient for monitoring
- Use separate logging table: Rejected as FetchRun is the right place for execution metadata

**Consequences:**
- Migration 0007 created to update FetchRun schema
- Admin interface updated to show new fields
- Celery tasks write state transitions and counters

---

### Celery Task Architecture
**Status:** Implemented

**Topic:** How Celery tasks orchestrate ingestion without duplicating business logic.

**Final Decision:**
- Created `ingest_source_task` as single orchestration task in `api/tasks.py`
- Task responsibilities: source validation, lock acquisition, pipeline execution, FetchRun lifecycle, error handling
- Business logic (parsing, normalization, validation, persistence) remains in existing pipeline modules
- Task delegates to `process_batch()` from ingestion pipeline
- Task handles lock acquisition/release, retry logic, and FetchRun state management
- Returns structured result dict with fetch_run_id and counts

**Rationale:**
- Separation of concerns: tasks orchestrate, pipeline processes
- Existing synchronous pipeline remains reusable for dry-run and manual commands
- No code duplication between task and command execution paths

**Alternatives Considered:**
- Move business logic into tasks: Rejected as it would duplicate code and break dry-run
- Create separate pipeline for Celery: Rejected as unnecessary complexity

**Consequences:**
- New `api/tasks.py` module with task orchestration
- `ingest_jobs` command continues to use synchronous pipeline
- Task and command share same `process_batch()` logic

---

### Distributed Locking Strategy
**Status:** Implemented

**Topic:** How to prevent concurrent ingestion for the same source across multiple workers.

**Final Decision:**
- Redis-based distributed locks using Redlock-style pattern with unique ownership tokens
- Lock key: `ingestion_lock:source:{source_id}`
- Lock lifetime: 3600 seconds (1 hour) by default
- Lock acquisition: `redis.set(key, unique_token, nx=True, ex=timeout)` - stores UUID token
- Lock release: Lua script for atomic compare-and-delete (verifies ownership before deletion)
- Functions: `acquire_source_lock()` returns token or None, `release_source_lock(token)` returns bool
- Lock acquisition failure: task ignores and exits (no retry)
- Lock release on error: always released in finally block with ownership verification
- Lock expiration: prevents deadlock if worker crashes
- Redis errors: raise `SourceLockError` for explicit handling

**Rationale:**
- Redis provides distributed coordination across workers
- Unique UUID token prevents one task from deleting another's lock after expiry
- Lua script ensures atomic compare-and-delete (safe release)
- 1-hour timeout covers normal ingestion plus retries
- Finally block ensures lock release even on errors
- Ownership verification prevents race conditions

**Alternatives Considered:**
- Blind key deletion: Rejected (unsafe, can delete another task's lock after expiry)
- Static lock value: Rejected (no ownership verification)
- Database-level lock: Rejected (doesn't work across workers with separate DB connections)
- Process-local lock: Rejected (doesn't prevent concurrent execution across workers)
- Celery's built-in lock: Not suitable for source-level locking (task-level only)
- Redis Redlock library: Rejected (additional dependency, overkill for single-source locks)

**Consequences:**
- Lock functions in `api/tasks.py`: `acquire_source_lock()`, `release_source_lock()`
- Task acquires lock before ingestion, releases in finally block
- Redis URL configurable via `REDIS_LOCK_URL` setting (defaults to CELERY_BROKER_URL)
- Lua script stored as constant for atomic operations

**Failure Modes:**
- Redis unavailable: lock acquisition raises `SourceLockError`, task skipped
- Lock expiration: if task runs >1 hour, lock auto-expires (next task can proceed)
- Worker crash: lock auto-expires after timeout
- Wrong token on release: Lua script returns 0, lock not deleted (safe)

---

### FetchRun Reuse Across Retries
**Status:** Implemented

**Topic:** How to prevent duplicate FetchRun records when Celery retries a task.

**Final Decision:**
- FetchRun created once per logical execution, reused across retries via `celery_task_id` lookup
- `_create_fetch_run()` queries for existing FetchRun with matching `celery_task_id` before creating new
- If existing FetchRun found, return it (reuse instead of duplicate)
- Retry count and timestamp updated in exception handler before retry
- Terminal states (succeeded, failed, partially_succeeded) written once at completion
- Lock release in finally block regardless of retry state

**Rationale:**
- Celery retries use the same task ID across attempts
- Reusing FetchRun provides single audit trail per logical execution
- Prevents duplicate records conflating attempts with executions
- Retry tracking in single record provides clear history

**Alternatives Considered:**
- Create new FetchRun on every retry: Rejected (duplicates audit trail, conflates attempts with executions)
- Use database transactions for uniqueness: Rejected (adds complexity, Celery async makes transactional guarantees difficult)
- No FetchRun for retries: Rejected (loses retry history)

**Consequences:**
- `_create_fetch_run()` now checks for existing FetchRun before creating
- FetchRun filtering by `celery_task_id` ensures reuse
- Retry count and timestamp updated in exception handler
- Test added to verify FetchRun reuse logic

**Failure Modes:**
- If task_id is not unique across executions (unlikely), retries could conflate different executions
- Worker crash without finally execution could leave FetchRun in 'running' state (mitigated by lock expiry)

---

### Retry Policy
**Status:** Implemented
**Status:** Implemented

**Topic:** When and how to retry failed ingestion tasks.

**Final Decision:**
- Transient errors: retry with exponential backoff, max 3 retries
- Transient error types: requests.Timeout, requests.ConnectionError, HTTP 429, HTTP 5xx, RedisError
- Non-transient errors: no retry, immediate failure
- Non-transient error types: HTTP 4xx (except 429), ValueError, invalid configuration, malformed data
- Retry backoff: exponential with jitter, max 600 seconds (10 minutes)
- Retry-After header: if HTTP 429 includes Retry-After, use that value
- Retry count tracked in FetchRun.retry_count and FetchRun.last_retry_at
- Max retries exceeded: mark FetchRun as failed with "Max retries exceeded" error

**Rationale:**
- Transient errors are worth retrying (network issues, rate limits)
- Non-transient errors indicate real problems (config, data)
- Bounded retries prevent infinite loops
- Exponential backoff reduces load on failing sources
- Retry-After respects server-provided guidance

**Alternatives Considered:**
- Retry all errors: Rejected as it wastes resources on permanent failures
- No retries: Rejected as transient errors are common
- Unlimited retries: Rejected as it causes infinite loops

**Consequences:**
- Task decorator: `@shared_task(max_retries=3, autoretry_for=(requests.Timeout, ...), retry_backoff=True, retry_backoff_max=600, retry_jitter=True)`
- `is_transient_error()` function classifies errors
- `get_retry_after_seconds()` extracts Retry-After header
- Task checks `self.request.retries` vs `self.max_retries` before retry

---

### Celery Beat Scheduling
**Status:** Implemented

**Topic:** How to schedule periodic ingestion for active sources.

**Final Decision:**
- Use django-celery-beat's DatabaseScheduler for dynamic scheduling
- Provide `sync_beat_schedule` management command to sync IngestionSource to PeriodicTask table
- Command reads active IngestionSource records and creates/updates PeriodicTask entries
- Schedule interval based on `IngestionSource.fetch_interval_hours`
- Schedule mapping: 1h → hourly crontab, 6h → every 6h crontab, 12h → every 12h crontab, 24h → daily crontab
- Custom intervals: use IntervalSchedule with seconds (interval_hours * 3600)
- Task routing: all ingestion tasks use `fetch_queue`
- Inactive sources: corresponding PeriodicTask entries disabled automatically
- Command supports `--dry-run` flag for preview
- Manual sync required when adding/modifying sources

**Rationale:**
- Database scheduler allows dynamic changes without code deployment
- Manual sync command provides explicit control and auditability
- Source-specific intervals respect rate limits and update frequency
- fetch_queue isolation allows separate worker concurrency settings
- Avoids startup dependency on database for schedule generation

**Alternatives Considered:**
- Hardcoded schedule in code: Rejected as requires deployment for changes
- Dynamic schedule generation in celery.py: Rejected (startup dependency on database, complex error handling)
- Signal-based auto-sync on IngestionSource save: Rejected (database writes trigger schedule changes, potential race conditions)
- Use cron on host: Rejected as it doesn't integrate with Celery
- Single queue for all tasks: Rejected as it prevents per-queue concurrency tuning

**Consequences:**
- New `api/management/commands/sync_beat_schedule.py` module
- `CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"` in base settings
- Worker command includes `-Q fetch_queue` to process ingestion tasks
- Django admin interface for PeriodicTask management
- Operator must run `python manage.py sync_beat_schedule` after source changes

**Deployment Requirement:**
- Single Beat process required (multiple Beats would create duplicate schedules)
- Run sync command on startup or after source configuration changes

---

### Spotify Request-Delay Enforcement
**Status:** Implemented

**Topic:** How to respect Spotify's crawl-delay requirement from robots.txt.

**Final Decision:**
- Detect Spotify sources by checking source name or scraper class for "spotify" or "lever"
- If detected, apply 1-second sleep before fetch
- Implementation: `time.sleep(1)` before `scraper.fetch()`
- Only applied to identified Spotify/Lever sources
- Not applied to other sources (no universal delay)

**Rationale:**
- Respects documented crawl-delay requirement
- Minimal impact on other sources
- Simple implementation without complex rate-limiting framework

**Alternatives Considered:**
- Universal 1-second delay for all sources: Rejected as unnecessary for sources without crawl-delay
- Sophisticated rate-limiting library: Rejected as overkill for Phase 2C
- Ignore crawl-delay: Rejected as it violates robots.txt

**Consequences:**
- Delay added in `ingest_source_task()` before fetch
- Sources without crawl-delay not affected
- Future phase may add per-source delay configuration

---

### Concurrency Configuration
**Status:** Implemented

**Topic:** Worker concurrency settings for Docker Compose.

**Final Decision:**
- Worker concurrency: `-c 2` (2 worker processes)
- Task limit per child: `--max-tasks-per-child=1000` (prevent memory leaks)
- Queue configuration: `-Q default,fetch_queue,parse_queue,match_queue`
- Concurrency aligns with Decision 6 (fetch_queue=2 proposed)
- Health check: `celery -A config inspect ping` every 30s

**Rationale:**
- Lower concurrency respects rate limits (fetch_queue specifically)
- max-tasks-per-child prevents long-running memory accumulation
- Health check enables Docker Compose restart on failure

**Alternatives Considered:**
- Default concurrency (CPU count): Rejected as too high for rate-limited fetching
- No max-tasks-per-child: Rejected as memory leaks accumulate over time
- No health check: Rejected as no recovery from worker crashes

**Consequences:**
- Docker Compose worker command updated with concurrency settings
- Health check enables orchestration-level recovery
- Note: parse_queue and match_queue not yet used (future phases)

---

### Operational Management Commands
**Status:** Implemented

**Topic:** Management commands for operational visibility and manual triggering.

**Final Decision:**
- `inspect_fetch_runs`: View recent FetchRun records with filtering
  - Options: `--source <id>`, `--status <status>`, `--limit <n>`
  - Displays: source, status, counters, error messages, timestamps
- `trigger_ingestion`: Manually trigger ingestion for a source via Celery
  - Option: `--source <id>` (required)
  - Returns: Celery task ID for tracking
- `ingest_jobs`: Retained with dry-run support
  - Updated to suggest `trigger_ingestion` for background execution

**Rationale:**
- Inspect command enables debugging and monitoring
- Trigger command supports manual ingestion without waiting for schedule
- Dry-run command remains for validation

**Alternatives Considered:**
- No manual commands: Rejected as operational need for manual triggers
- Web admin only: Rejected as CLI is faster for operations

**Consequences:**
- New management commands in `api/management/commands/`
- Commands respect concurrency protection (trigger uses same task)
- Dry-run continues to use synchronous pipeline
- Both sources have robots.txt permission and no authentication requirement
- Both sources provide stable JSON responses with application URLs

**Rationale:**
- Greenhouse and Lever are well-documented ATS ecosystems with public APIs
- Both require no authentication and allow robots.txt access
- Structured JSON responses simplify parsing and reduce errors
- Direct application URLs available in responses
- Good test coverage with fixture data possible

**Alternatives Considered:**
- Ashby ATS: Rejected due to robots.txt disallowing `/api/` path
- Workable ATS: Rejected due to restrictive rate limit (8 requests in 40 seconds)
- Additional Greenhouse or Lever boards: Deferred to future phases (2 sources sufficient for MVP)

**Consequences:**
- `GreenhouseStripeScraper` class implemented in `api/ingestion/scrapers/greenhouse_stripe.py`
- `LeverSpotifyScraper` class implemented in `api/ingestion/scrapers/lever_spotify.py`
- Both scrapers registered in `_ALLOWED_SCRAPERS` registry
- Fixture data saved under `backend/api/tests/fixtures/ingestion/`
- Source research documented in `docs/INGESTION_SOURCES.md`

---

### HTTP Client Implementation
**Status:** Implemented

**Topic:** HTTP client library and configuration for scrapers.

**Final Decision:**
- Use `requests` library for HTTP client (already in pyproject.toml dependencies)
- Explicit connection and read timeouts: (10, 30) seconds
- Descriptive User-Agent header: "MatchHire-Ingestion/1.0 (+https://github.com/Namraa310806/MatchHire)"
- Use requests.Session for connection pooling
- Handle HTTP failures explicitly with exception types
- Handle invalid JSON with JSONDecodeError

**Rationale:**
- `requests` is already listed in Phase 0 decision 7 as the HTTP library
- Explicit timeouts prevent hanging requests
- Descriptive User-Agent allows source identification
- Session object provides connection pooling for efficiency

**Alternatives Considered:**
- Playwright: Rejected for JSON APIs (overkill for simple HTTP requests)
- Custom HTTP client: Rejected as requests is well-tested and maintained

**Consequences:**
- Added `requests>=2.31.0` to pyproject.toml dependencies
- Both scrapers use requests.Session internally
- Tests mock session.get() for offline testing

---

### Dry-Run Management Command
**Status:** Implemented

**Topic:** Django management command for job ingestion with dry-run support.

**Final Decision:**
- Implemented `python manage.py ingest_jobs --source <source-name> --dry-run`
- Command loads IngestionSource by name
- Resolves scraper through registry
- Fetches, parses, normalizes, validates records
- Displays summary of what would be created/updated/skipped
- `--dry-run` flag skips persistence stage entirely
- Dry-run verification compares job count before and after to ensure no writes occurred
- Real ingestion requires explicit invocation (no --dry-run flag)

**Rationale:**
- Dry-run allows previewing ingestion without side effects
- Verification step ensures dry-run guarantee is maintained
- Command-line interface consistent with Django conventions
- Summary output provides clear visibility into ingestion results

**Alternatives Considered:**
- No dry-run mode: Rejected as it prevents safe testing
- Always dry-run by default: Rejected as it requires explicit flag for real ingestion
- Separate command for dry-run: Rejected as single command with flag is simpler

**Consequences:**
- Management command created at `api/management/commands/ingest_jobs.py`
- Pipeline updated with `dry_run` parameter to skip persistence
- Management directory structure created
- Command reports job count before/after for verification

---

### Fixture Data Organization
**Status:** Implemented

**Topic:** Organization and structure of test fixture data.

**Final Decision:**
- Fixtures stored under `backend/api/tests/fixtures/ingestion/`
- Sample fixtures: `stripe_greenhouse_sample.json`, `spotify_lever_sample.json`
- Fixtures contain realistic sanitized job data (2-3 jobs each)
- Fixtures exclude credentials, cookies, personal data
- Tests use fixtures with mocked HTTP responses
- Tests do not depend on live network availability

**Rationale:**
- Sanitized fixtures enable offline testing
- Separate fixture files per source keeps organization clear
- No credentials or sensitive data in fixtures prevents security issues
- Mocked HTTP responses ensure test reliability and speed

**Alternatives Considered:**
- Live network tests: Rejected as they make tests flaky and slow
- Full response fixtures: Rejected as they may contain unnecessary data
- No fixtures (only live tests): Rejected as it prevents offline testing

**Consequences:**
- Fixture directory structure created
- 39 new tests added (18 for Greenhouse, 21 for Lever)
- All tests pass (170 total: 131 Phase 2A + 39 Phase 2B)
- Tests use unittest.mock.patch for HTTP mocking

---

### Source-Specific Test Coverage
**Status:** Implemented

**Topic:** Test coverage for real scrapers.

**Final Decision:**
- Source-specific test files: `test_greenhouse_stripe.py`, `test_lever_spotify.py`
- Tests cover: fetch, parse, validate, error handling, edge cases
- Tests use fixtures and mocked HTTP responses
- Tests verify: HTML unescaping, date parsing, remote type detection, salary extraction
- Tests verify: missing required fields, invalid JSON, HTTP errors
- All Phase 2A tests remain passing (no regressions)

**Rationale:**
- Source-specific tests isolate scraper logic
- Comprehensive coverage ensures reliability
- Fixture-based tests are fast and deterministic
- Edge case testing prevents production issues

**Alternatives Considered:**
- Generic scraper tests only: Rejected as they wouldn't test source-specific logic
- Integration tests with live endpoints: Rejected as they're flaky and require network

**Consequences:**
- 39 new tests added (Phase 2B)
- All 170 tests pass (131 Phase 2A + 39 Phase 2B)
- Ruff linting passes with fixes
- MyPy type checking passes with fixes
- Django system check passes

---

### Application URL Verification
**Status:** Verified

**Topic:** Manual verification of application URLs from fixtures.

**Final Decision:**
- Verified 3 application URLs manually (2 Stripe, 1 Spotify)
- All URLs open to valid job pages with correct titles and descriptions
- Stripe URLs: https://stripe.com/jobs/search?gh_jid=8172510 (Abuse Investigator), https://stripe.com/jobs/search?gh_jid=8265686 (Writer, Content Marketing)
- Spotify URL: https://jobs.lever.co/spotify/2a55d6c9-c564-443a-be3e-a3851db5a93b (Account Executive - Commercial)
- Verification date: 2026-11-03
- No fabricated URLs; all from actual fixture data

**Rationale:**
- Manual verification ensures application URLs are functional
- Confirms scraper correctly extracts and stores application URLs
- Prevents broken application links in production

**Alternatives Considered:**
- Skip verification: Rejected as broken URLs would be a critical failure
- Automated verification: Deferred as manual verification sufficient for Phase 2B

**Consequences:**
- Application URLs verified as working
- Scraper URL extraction logic validated
- Documentation updated with verification results

---

## Phase 2B Summary

**Implemented:**
- 2 real company scrapers (Stripe/Greenhouse, Spotify/Lever)
- Scraper registry updated with real scrapers
- 39 new tests with fixtures and mocked HTTP
- Dry-run management command with verification
- Source research documented in INGESTION_SOURCES.md
- Application URLs manually verified
- All quality checks passing (ruff, mypy, Django check)

**Not Implemented (Per Phase 2B Scope):**
- Third source (2 sources sufficient per specification)
- Celery scheduling
- Celery Beat
- Automatic recurring fetches
- Retry orchestration
- Playwright/browser automation
- Matching algorithms
- Resume parsing
- Frontend work
- Recruiter functionality
- Payments or subscriptions

**Test Results:**
- Command: `uv run pytest api/tests/test_ingestion/ -v`
- Result: 170 passed in 1.66s (131 Phase 2A + 39 Phase 2B)
- Exit code: 0

**Quality Checks:**
- Ruff: All checks passed
- MyPy: Success: no issues found in 47 source files
- Django check: System check identified no issues (0 silenced)

**Git Status:**
- Branch: main
- Working tree: Uncommitted changes (Phase 2B implementation)
- Latest commit: 9d2e824 phase2a: implement job ingestion pipeline foundation
- Fail-fast validation for unknown or invalid scrapers
- Registry can be extended in future phases without code changes

**Alternatives Considered:**
- Direct import based on string: Rejected as security risk (arbitrary imports)
- Dynamic class loading from plugin system: Rejected as overengineering for this phase
- Configuration file for scrapers: Rejected as database field is sufficient

**Consequences:**
- Registry is module-level state (shared across application)
- Only FakeScraper registered in Phase 2A
- Real scrapers will be registered in future phases

---

### Required Years of Experience Mapping
**Status:** Implemented

**Topic:** How extracted `required_yoe` maps to Job model fields.

**Final Decision:**
- `required_yoe` from extraction is mapped to `experience_min_years` in Job model
- If `experience_min_years` is already set in the record, it takes precedence
- If `experience_min_years` is None but `required_yoe` is set, use `required_yoe`
- `experience_max_years` is not populated from extraction (ranges not extracted in Phase 2A)

**Rationale:**
- Job model has `experience_min_years` and `experience_max_years` for ranges
- Extraction produces a single value (`required_yoe`)
- Mapping to `experience_min_years` is the natural fit for "minimum required"
- Allows explicit record-level values to override extraction

**Alternatives Considered:**
- Store as separate field: Rejected as Job model already has experience fields
- Ignore extraction result for persistence: Rejected as it loses extracted data
- Store in both min and max: Rejected as extraction doesn't produce ranges

**Consequences:**
- Extraction result used in persistence via mapping
- Test for experience extraction updated to check `experience_min_years`
- Future phases may add range extraction for `experience_max_years`

---

### Skill Dictionary Scope
**Status:** Implemented

**Topic:** Size and composition of skills dictionary for Phase 2A.

**Final Decision:**
- Implemented representative skills dictionary with ~30 terms
- Covers programming languages, frameworks, tools, and platforms
- Includes canonical names and aliases (e.g., "js" → "JavaScript", "k8s" → "Kubernetes")
- Dictionary is replaceable (not hardcoded in extraction logic)
- Designed for expansion to 500+ terms in production per Decision 3

**Rationale:**
- Representative subset sufficient for Phase 2A testing
- Demonstrates the pattern without implementing full vocabulary
- Future migration can expand to full 500+ term vocabulary
- Replaceable design allows vocabulary updates without code changes

**Alternatives Considered:**
- Implement full 500+ term vocabulary: Rejected as outside Phase 2A scope
- Use no skills dictionary: Rejected as it doesn't demonstrate the pattern
- Hardcode in extraction logic: Rejected as it prevents vocabulary updates

**Consequences:**
- Skills extraction works with subset for testing
- Future vocabulary expansion will be migration-based
- Dictionary is in `skill_extraction.py` for easy replacement

---

### Description Length Limit
**Status:** Implemented

**Topic:** Maximum description length for normalization.

**Final Decision:**
- Set `MAX_DESCRIPTION_LENGTH = 50000` characters in normalization
- Descriptions exceeding this limit are rejected with ValueError
- Limit chosen based on practical considerations (not from schema)

**Rationale:**
- Prevents abusive or malformed records from consuming excessive storage
- 50k characters is generous (approximately 10k words)
- Schema TextField has no hard limit, but application-level validation is prudent
- Rejects obviously oversized descriptions early in pipeline

**Alternatives Considered:**
- No limit: Rejected as it doesn't prevent abuse
- Schema-level limit: Rejected as TextField doesn't support max_length
- Much smaller limit (e.g., 10k): Rejected as too restrictive for legitimate long descriptions

**Consequences:**
- Normalization rejects oversized descriptions
- Validation error reported to caller
- Configurable constant for future adjustment

---

### Shared Scraper Parsing-Error Contract
**Status:** Implemented

**Topic:** How scrapers report parsing errors to the ingestion pipeline.

**Final Decision:**
- Base class contract: `BaseJobScraper` provides shared error-reporting mechanism
- Error representation: List of tuples `(raw_record: dict, error_msg: str)` stored in `parse_errors` attribute
- Error collection: Each scraper initializes with empty `parse_errors` list via `__init__()`
- Error recording: Scrapers use `_record_parse_error(raw_record, error_msg)` helper method
- Error lifecycle: Each `parse()` invocation must call `_clear_parse_errors()` at start to prevent error leakage between batches
- Pipeline consumption: Pipeline reads `scraper.parse_errors` directly (no `hasattr` check needed - it's guaranteed by base class)
- Public signature unchanged: `parse(raw: list[dict]) -> list[JobRecord]` - error reporting is side-channel, not part of return value
- Malformed record handling: Scrapers catch exceptions per-record, record error via base helper, and continue parsing remaining records
- Valid records continue: Records that parse successfully continue through the pipeline even when other records in the same batch fail
- Error attribution: Each error includes the original raw input for debugging and attribution

**Rationale:**
- Formalizing the contract in the base class ensures all scrapers (including future production scrapers) implement error reporting consistently
- Base class initialization guarantees `parse_errors` attribute exists for all scraper instances
- Explicit `_clear_parse_errors()` prevents error leakage between parse invocations
- Helper method `_record_parse_error()` provides consistent error format
- Removing `hasattr` check from pipeline eliminates FakeScraper-specific assumptions
- Side-channel error reporting keeps the public signature simple (returns only valid records)

**Alternatives Considered:**
- Return errors from parse() method: Rejected as it would complicate the public signature and require handling errors in every caller
- Use exceptions for errors: Rejected as exceptions would stop parsing of remaining records in the batch
- Log errors only: Rejected as it loses attribution and makes debugging difficult
- FakeScraper-specific implementation: Rejected as production scrapers wouldn't know to implement it

**Consequences:**
- All scrapers must call `_clear_parse_errors()` at start of `parse()`
- All scrapers must use `_record_parse_error()` for parsing failures
- Pipeline reads `scraper.parse_errors` without `hasattr` check
- Errors are guaranteed to be available for any BaseJobScraper implementation
- Test added using SimpleTestScraper (independent of FakeScraper) to verify contract

---

## Phase 3A: Shared Skill Extraction

### Versioned Skills Dictionary
**Status:** Implemented

**Topic:** Structure and implementation of the versioned skills dictionary.

**Final Decision:**
- Dictionary stored as JSON data file (not hardcoded Python dict)
- File location: `backend/api/extraction/skills_dictionary.json`
- Dictionary version: 1.0.0
- Target: 500+ canonical skills with aliases and categories
- Structure: Top-level object with version, last_updated, description, and skills object
- Skills organized by category (Programming Languages, Backend, Frontend, Databases, Cloud and DevOps, Data Engineering, Machine Learning and AI, Security, Testing, Tools and Platforms, Mobile Development, Embedded Systems)
- Each skill entry: canonical name, aliases list, optional metadata dict
- Validation on load: checks for duplicate canonical names, ambiguous aliases, required fields
- Singleton pattern: global instance cached to avoid repeated file I/O
- No external service queries at runtime (offline dictionary)
- Updates reviewable through ordinary data-file changes

**Rationale:**
- JSON data file is easier to review and edit than large Python dict
- Version tracking enables migration planning
- Category organization improves maintainability
- Validation prevents silent errors
- Singleton pattern improves performance
- Offline operation avoids external dependencies

**Alternatives Considered:**
- Hardcoded Python dict: Rejected as hard to review and update
- Database storage: Rejected as adds complexity and database dependency
- External API: Rejected as violates offline requirement
- YAML format: Rejected as JSON is more standard and easier to parse

**Consequences:**
- SkillsDictionary class with validation and alias resolution
- Global `get_skills_dictionary()` function for singleton access
- Dictionary version tracking for future migrations
- Tests for validation, alias resolution, and duplicate detection

---

### Skill Extraction Engine
**Status:** Implemented

**Topic:** Implementation of skill extraction with word-boundary-aware matching.

**Final Decision:**
- Separate module: `api/extraction/skill_extractor.py`
- Function: `extract_skills(text)` returns list of SkillMatch objects
- Matching: case-insensitive, word-boundary-aware using regex
- Alias resolution: all aliases map to canonical names
- Output: deduplicated, sorted deterministically by canonical name
- Special handling: dots (Node.js), slashes (CI/CD), spaces (REST API), special chars (C++, C#, .NET)
- False positive prevention: word boundaries for single-letter skills (C, R, Go)
- Performance: efficient regex pattern building, cached dictionary
- Separation: extraction logic separate from persistence (testable independently)

**Rationale:**
- Word boundaries prevent false positives (e.g., "Go" in "going")
- Case-insensitive matching improves recall
- Alias resolution normalizes skill names
- Deterministic output aids testing and reproducibility
- Separation of concerns enables independent testing

**Alternatives Considered:**
- Naïve substring matching: Rejected (high false positive rate)
- NLP-based extraction: Rejected as overkill for Phase 3A
- External library: Rejected to avoid additional dependencies
- Case-sensitive matching: Rejected (reduces recall)

**Consequences:**
- `extract_skills()` function with comprehensive word-boundary logic
- `_match_skill()` helper for pattern matching with special char handling
- 500+ skill patterns with aliases resolved to canonical names
- Comprehensive test coverage for edge cases

---

### Domain Keyword Extraction
**Status:** Implemented

**Topic:** Implementation of domain keyword extraction separate from technical skills.

**Final Decision:**
- Separate module: `api/extraction/domain_keywords.py`
- Fixed vocabulary separate from skills dictionary
- Function: `extract_domain_keywords(text)` returns list of DomainKeywordMatch objects
- Keywords represent domains/fields (NLP, Fintech, VLSI) not technical skills
- Word-boundary-aware matching similar to skill extraction
- Categories: AI/ML, Data Science, Industry verticals (Fintech, Healthtech), DevOps, Security, etc.
- No overlap with technical skills (distinct concepts)
- Used for Jaccard matching signal (not skill overlap)

**Rationale:**
- Domain keywords are conceptually different from technical skills
- Separate vocabulary prevents conflating the two
- Jaccard matching on domains provides complementary signal to skill matching
- Fixed vocabulary simpler than versioned dictionary for this use case

**Alternatives Considered:**
- Reuse skills dictionary: Rejected (conflates technical skills with domains)
- NLP-based domain detection: Rejected as overkill for Phase 3A
- No domain extraction: Rejected (loses valuable matching signal)

**Consequences:**
- Fixed domain keyword vocabulary in code (not JSON)
- `extract_domain_keywords()` function
- Domain keywords distinct from skills in matching logic
- Tests for domain keyword extraction and false positive prevention

---

### Years of Experience Estimator
**Status:** Implemented

**Topic:** Implementation of conservative experience estimation from resume text.

**Final Decision:**
- Separate module: `api/extraction/experience_estimator.py`
- Function: `estimate_experience_years(text)` returns ExperienceEstimate object
- Priority: explicit statements > date ranges > internship counting
- Internship weighting: 0.5 years (6 months) per internship per SPEC.md
- Overlap handling: merge overlapping periods to avoid double-counting
- Minimum threshold: roles < 1 month ignored
- Returns null when experience cannot be reliably determined
- Does not infer from graduation year alone
- Confidence levels: high (explicit), medium (date ranges), low (internships), none (unknown)
- Methodology field describes how estimate was derived

**Rationale:**
- Conservative estimation avoids false claims
- Internship weighting acknowledges partial experience
- Overlap merging prevents double-counting
- Null return for unknown data prevents false positives
- Confidence levels communicate estimate reliability

**Alternatives Considered:**
- Infer from graduation year: Rejected (inaccurate)
- Count all experience equally: Rejected (internships different)
- Always return a number: Rejected (false confidence)
- NLP-based extraction: Rejected as overkill for Phase 3A

**Consequences:**
- `estimate_experience_years()` with multi-priority extraction
- `_extract_explicit_total_experience()` for high-confidence statements
- `_extract_employment_periods()` for date ranges
- `_sum_employment_periods()` with overlap merging and internship weighting
- `_count_internships()` as fallback
- ExperienceEstimate dataclass with confidence and methodology

---

### Job Ingestion Integration
**Status:** Implemented

**Topic:** Integration of shared extractor with existing job ingestion pipeline.

**Final Decision:**
- Updated `api/ingestion/skill_extraction.py` to use shared extractor
- Legacy interface preserved for backward compatibility
- `extract_skills()` now returns list of canonical names (not SkillMatch objects)
- Shared extractor loaded via `api.extraction.extract_skills`
- Existing scraper interfaces unchanged
- JobRecord continues to use canonical skill names
- JobSkill relationships remain compatible with existing schema
- No duplicate Skill records created
- Preserves existing ingestion idempotency and hashing behavior
- No second job persistence path introduced
- Job-creation invariant maintained

**Rationale:**
- Minimal changes to existing pipeline reduce risk
- Backward compatibility prevents breaking changes
- Shared extractor provides better coverage (500+ vs 30 skills)
- Existing tests continue to pass with interface compatibility

**Alternatives Considered:**
- Replace entire pipeline: Rejected (high risk, unnecessary)
- Create parallel extraction path: Rejected (violates single-path invariant)
- Break backward compatibility: Rejected (breaking change)

**Consequences:**
- Updated `api/ingestion/skill_extraction.py` as thin wrapper
- Shared extractor used by both ingestion and future resume parsing
- Existing job ingestion tests continue to pass
- Skill extraction now uses 500+ term vocabulary

---

### Job Retagging Command
**Status:** Implemented

**Topic:** Safe management command for retagging existing jobs with new dictionary.

**Final Decision:**
- Command: `python manage.py retag_skills`
- Default mode: dry-run (no writes)
- Explicit commit: `--commit` flag to apply changes
- Limit option: `--limit` for testing with subset of jobs
- Reporting: jobs inspected, skills detected, additions, removals, unchanged, errors
- Transaction safety: each job updated in transaction (atomic)
- Idempotency: running twice on same state produces no changes
- Preserves unrelated job fields (title, description, etc.)
- Never deactivates jobs or modifies source identifiers
- Skills not in vocabulary are ignored (existing behavior)
- Rollback strategy: manual review of dry-run output before commit

**Rationale:**
- Dry-run default prevents accidental data modification
- Transaction safety ensures atomic updates
- Idempotency enables safe re-runs
- Clear reporting provides audit trail
- Limit option enables safe testing

**Alternatives Considered:**
- Automatic retagging in migration: Rejected (no review, unsafe)
- No dry-run mode: Rejected (unsafe, no preview)
- Modify job records directly: Rejected (bypasses model logic)

**Consequences:**
- `api/management/commands/retag_skills.py` command
- Dry-run by default, explicit commit required
- Transaction-safe updates per job
- Comprehensive reporting of changes
- Safe testing with --limit option

---

### Seed Data Update
**Status:** Implemented

**Topic:** Update seed_dev_data command to use versioned skills dictionary.

**Final Decision:**
- Updated `_seed_skills()` to load from versioned dictionary
- Uses `get_skills_dictionary()` singleton
- Creates all 500+ skills from dictionary with correct categories
- Dictionary version reported in output
- Replaces hardcoded 20-skill list

**Rationale:**
- Consistency between seed data and production vocabulary
- Automatic updates when dictionary version changes
- Correct categories from dictionary

**Alternatives Considered:**
- Keep hardcoded list: Rejected (inconsistent with dictionary)
- Seed only subset: Rejected (limits testing coverage)

**Consequences:**
- Seed data now uses full 500+ skill vocabulary
- Categories populated from dictionary
- Development environment has complete skill set for testing

---

## Phase 3B: Asynchronous Resume Upload & Parsing Pipeline

### Authentication Transport for Resume Endpoints
**Status:** Implemented

**Topic:** How candidates authenticate for resume endpoints given Decision 8.

**Final Decision:**
- Implemented SimpleJWT (`djangorestframework-simplejwt`) with token blacklist.
- Browser transport: `POST /api/auth/login/` sets httpOnly `mh_access` /
  `mh_refresh` cookies; tokens are never returned in the JSON body.
- Non-browser transport: `POST /api/auth/token/` and
  `/api/auth/token/refresh/` return JWT pairs as JSON (Bearer).
- `CookieOrBearerJWTAuthentication` checks the cookie first, then the
  `Authorization: Bearer` header.
- `POST /api/auth/register/` creates user + CandidateProfile;
  `POST /api/auth/logout/` blacklists the refresh token and clears cookies.
- JWT lifetimes per Decision 8: 15-minute access, 7-day refresh with rotation.

**Rationale:** Decision 8 mandates cookie transport for browsers and Bearer
for non-browser clients; no auth endpoints existed before this phase.

**Alternatives Considered:**
- Session auth only: Rejected (Decision 8 specifies JWT).
- JSON tokens for browsers: Rejected (violates Decision 8).

**Consequences:**
- New dependency `djangorestframework-simplejwt`; `token_blacklist` app added.
- Cookie settings configurable via `JWT_COOKIE_*` env vars.

---

### Resume API Surface
**Status:** Implemented (paths chosen by implementer; documented in
docs/RESUME_PROCESSING.md)

**Final Decision:**
- `POST /api/resumes/` — multipart upload (`file`, `consent`), returns 202
  with `task_id`, `status`, `status_url`.
- `GET /api/resumes/status/<task_id>/` — owner-only status; 404 for other
  candidates' tasks and expired records.
- `DELETE /api/resumes/` — deletes file + upload metadata; extracted profile
  data retained per Decision 9.

**Rationale:** SPEC defines no resume endpoints; a single-resource REST shape
was chosen and documented rather than inventing competing structures.

---

### Resume Task Status Storage and TTL
**Status:** Proposed (TTL value pending approval)

**Final Decision:**
- Status records stored in Django cache (Redis in deployment) as JSON under
  `resume:task:<task_id>`.
- TTL: `RESUME_TASK_STATUS_TTL_SECONDS`, default 86400 (24h). **PROPOSED —
  no spec-defined TTL exists; requires stakeholder approval.**
- Statuses: queued, processing, completed, partial, failed. Safe error
  categories only; no resume content, paths, or exception details.

**Rationale:** Consistent with existing Redis-centric architecture (locks,
broker) and Celery's default 1-day result expiry.

**Unresolved:** Approved TTL value.

---

## Phase 3C: GitHub Profile Ingestion — Evidence Model (Gate 2)

### Source-Aware Skill Evidence
**Status:** Approved design; schema/helpers implemented (Gate 2). GitHub API integration pending (Gates 3–4).

**Final Decision:**
- `CandidateSkill` remains the merged skill set consumed by matching; provenance lives in new `CandidateSkillEvidence` table (`candidate`, `skill`, `source` ∈ {manual, resume, github}, `detail` JSON).
- Unique `(candidate, skill, source)`: a skill reported by two sources yields two evidence rows and one merged `CandidateSkill` row.
- The "every CandidateSkill has ≥1 evidence row" invariant is **application-enforced via `api/evidence.py` transactional helpers, not a DB constraint**. Direct ORM writes (test fixtures, ad-hoc shells) can violate it.
- Helpers: `link_skill` (additive upsert), `replace_source_evidence` (atomic source-scoped replace + reconcile; resume source rejected), `remove_source_evidence` (disconnect), `reconcile_candidate_skills` (deletes CandidateSkill rows with zero remaining evidence; only after source-scoped deletes).
- Writer inventory: resume persistence (`api/resume/services.py`) and `seed_dev_data` are the only non-test CandidateSkill writers; both route through helpers. Resume writes `source="resume"` evidence with additive-only semantics (Phase 3B behavior preserved). Seed writes `source="manual"` evidence idempotently.
- Migration 0009 backfills `source="manual"` evidence for all pre-existing CandidateSkill rows. **Limitation:** rows written by the resume task before 3C cannot be reliably attributed and are labeled `manual`.
- Resume evidence is cumulative (upsert-only, matching 3B never-delete semantics); GitHub evidence is a current-snapshot replace per sync. This asymmetry is deliberate.

**Alternatives Considered:**
- `source` column on `CandidateSkill` with `(candidate, skill, source)` uniqueness: rejected — conflates merged-set membership with provenance and complicates the existing unique constraint.
- Generic provenance framework: rejected as premature; smallest maintainable design chosen.

---

### GitHub Account Identity
**Status:** Implemented (Gates 3–4). API contract: `docs/GITHUB_INTEGRATION.md`.

**Final Decision:**
- `CandidateGitHubProfile` (OneToOne CandidateProfile): `github_user_id` (unique, nullable) is the **authoritative account identity**; `github_username` stored lowercase-normalized + unique (GitHub logins are case-insensitive).
- No per-user GitHub credentials stored. A shared app token lives in `GITHUB_TOKEN` env config only (per MatchHire_Prompt_Playbook phase3).
- Connect resolves identity via `GET /users/{login}` before writing; same account on another candidate → 409. Sync re-verifies `github_user_id` inside the persist transaction; mismatch → `identity_mismatch` failure, nothing written. Same id + changed login → GitHub rename, username updated.
- `sync_token` UUID regenerated per connect/re-sync invalidates in-flight tasks; `active_sync_task_id` lets disconnect fail the pending status record. Snapshot fields and `last_synced_at` write only on successful sync — failed syncs preserve the last good snapshot.
- All repo metadata and README content is untrusted input: data-only into `extract_skills`, never executed/rendered; API paths built from validated owner/name fields.

**Alternatives Considered:**
- Per-user OAuth/PAT: rejected — playbook specifies username + app token; avoids credential storage entirely.
- Username as identity: rejected — usernames are mutable/reassignable; numeric id is stable.

---

### GitHub Sync Semantics
**Status:** Implemented (Gates 3–4).

**Final Decision:**
- Endpoints (planned): `POST /api/profile/github/` (connect/re-sync → 202 + task_id), `GET` (own status), `DELETE` (disconnect), `GET .../status/<task_id>/` (owner-only, 404 non-leak).
- Task on `parse_queue`; per-task cache lock; terminal-status short-circuit; transient retry (429/5xx/timeout, ≤3, backoff + Retry-After); permanent fail for 404/401/identity_mismatch/disconnected/superseded.
- Disconnect transaction: fail pending status → delete github evidence → reconcile → delete connection. Persist transaction re-locks the connection row and verifies existence + sync_token + github_user_id before writing — a stale task cannot recreate a connection or restore deleted evidence.
- Language weighting: bytes-by-language aggregated across eligible repos (repo-size-by-language per playbook), chosen over repo count.
- Skip forks, archived, and empty repos; caps on repo count and README fetches (env-configurable).

**Unresolved:** Status TTL, repo/README caps, throttle rate (proposed values pending approval, same convention as 3B).

---

### Resume Upload Limits and Throttling
**Status:** Proposed (values pending approval)

**Final Decision:**
- `RESUME_MAX_UPLOAD_BYTES` default 10 MiB (**PROPOSED** — SPEC defines no
  size limit).
- No page-count limit enforced (SPEC specifies none).
- `RESUME_UPLOAD_THROTTLE_RATE` default `10/hour` per user (**PROPOSED**).
- `AUTH_THROTTLE_RATE` default `20/minute` (**PROPOSED**).

**Unresolved:** Approved numeric values.

---

### Resume Storage Backend
**Status:** Implemented

**Final Decision:**
- Django default storage via `STORAGES`: `FileSystemStorage` at `MEDIA_ROOT`
  locally; `S3Boto3Storage` (django-storages) when
  `AWS_STORAGE_BUCKET_NAME` is set (R2 via `AWS_S3_ENDPOINT_URL`).
- Server-generated names `resumes/<profile_id>/<uuid>.pdf`;
  `AWS_S3_FILE_OVERWRITE=False`.

**Rationale:** Reuses Django's storage API; no second abstraction; no
hardcoded credentials or bucket names.

---

### Resume Extraction and Persistence Semantics
**Status:** Implemented

**Final Decision:**
- Phase 3A shared extractors only (`extract_skills`,
  `extract_domain_keywords`, `estimate_experience_years`); no second
  implementation or duplicated dictionary.
- Skills persisted as `Skill`/`CandidateSkill` rows (canonical names only).
- Domain keywords persisted to new `CandidateProfile.extracted_domain_keywords`
  JSONField (no relational table exists in the schema).
- `total_experience_years` is filled from the estimate ONLY when currently
  NULL; an explicit user value is never overwritten. The schema has no
  explicit-vs-estimated flag — recorded as a limitation.
- No `WorkExperience` rows are fabricated from resume text.
- Staleness: `expected_resume_name` checked before file read and again under
  `select_for_update` inside the persistence transaction; old tasks fail with
  `resume_replaced`/`resume_deleted`.
- Matching-cache invalidation: minimal `invalidate_matching_caches()` stub
  deleting `match:scores:candidate:<id>` until the matching engine exists.

**Rationale:** Data-model constraints; conservative non-fabrication per
Phase 3A estimator contract.

**Unresolved:** Whether/how to distinguish estimated vs explicit experience
(schema lacks a flag); dedicated domain-keyword storage; match-score
recalculation after resume deletion (Decision 9 open item).

---

### Resume Deletion Semantics
**Status:** Implemented per Decision 9

**Final Decision:**
- `DELETE /api/resumes/` removes the file, clears `resume_file`,
  `resume_uploaded_at`, `resume_consent_given`; retains all extracted profile
  data. No retention schedule implemented (periods unresolved pending legal
  review). No PII or resume text in logs or status payloads.

---

## Phase 4 Gate 1: v0 Matching Engine

### Matcher Package Location and Purity
**Status:** Implemented (Gate 1)

**Final Decision:**
- Matching core lives in `backend/api/matching/` (the playbook's
  `matchhire/matching/` path was adapted to this repo's `backend/api`
  package root).
- The core (`config`, `inputs`, `tfidf`, `experience`, `keywords`,
  `engine`) has zero Django imports, no DB/Redis/network access, and is
  importable without Django settings (verified by subprocess test).
- It reuses `api.extraction` (skills dictionary, domain keywords),
  which is already pure Python.

### TF-IDF IDF Without a Corpus
**Status:** Implemented (Gate 1); corpus fitting deferred to integration gate

**Final Decision:**
- Vocabulary = canonical skill names from the fixed skills dictionary
  (SPEC fixed-vocabulary strategy). Inputs may be aliases; unknown terms
  are dropped. Binary term frequency (skill sets carry no counts).
- `TfidfVectorizer.fit(corpus)` computes sklearn-style smoothed IDF
  `ln((N+1)/(df+1)) + 1`; `is_corpus_fitted` is True for a non-empty
  corpus. `TfidfVectorizer.uniform()` / `UNIFORM_VECTORIZER` gives every
  term weight 1.0 (binary cosine, explicitly NOT corpus-fitted TF-IDF);
  `fit(())` produces the same uniform weights with
  `is_corpus_fitted=False`.
- **Gate 1 review revision:** `match()` requires `vectorizer=` as a
  keyword-only argument with no default, so production scoring cannot
  silently use uniform weights — callers must pass `UNIFORM_VECTORIZER`
  or a fitted vectorizer explicitly. The low-level `skill_similarity()`
  helper keeps `UNIFORM_VECTORIZER` as a named, documented default.
  The integration gate will fit the vectorizer once over the active job
  skill corpus (`TfidfVectorizer.fit(job_skill_sets)`) and inject it
  into scoring.
- Pure Python chosen over scikit-learn/numpy: vocabulary is ~500 terms,
  sparse dict vectors are sufficient; no new dependencies added.

### Jaccard Empty-Set Behavior
**Status:** Proposed (SPEC is silent)

**Final Decision:**
- Both domain-keyword sets empty -> `keyword_overlap = 0.0` (no credit
  for absent data), consistent with the both-empty skill-similarity
  rule. Exactly one empty -> 0.0.

### Experience Range Edge Cases
**Status:** Implemented per SPEC

**Final Decision:**
- Job with `experience_max_years` set but `experience_min_years` unset
  is treated as a range starting at 0 ("up to X years") -> score 1.0
  for all candidates including unknown.
- `experience_max_years` does not enter the formula: SPEC caps at 1.0
  and never penalizes overqualification.
- Negative or non-finite experience values raise `ValueError`;
  non-numeric raises `TypeError`.

### MatchConfig Weight Validation
**Status:** Implemented

**Final Decision:**
- Weights must each be finite, non-negative, and sum to 1.0
  (tolerance 1e-9); violations raise `ValueError`/`TypeError`. This
  keeps the weighted total inside [0, 1] by construction.

### "81% worked example" — located, does not reproduce
**Status:** RESOLVED (documented, not forced)

The worked example exists in `MatchHire_Documentation_FINAL.pdf`
("Concrete Worked Example"): user skills {Python, Django, SQL, Redis}
vs job {Python, FastAPI, PostgreSQL, Redis} -> raw 0.78; experience
0.8y vs "0-1 year" -> 1.00; keywords {backend, REST, Django} vs
{backend, microservices, REST} -> 0.60; total 81%.

Those raw scores came from sklearn's TfidfVectorizer over raw text and
raw keyword terms — a different input representation than this engine's
canonical skill sets and fixed domain-keyword vocabulary. Under the v0
contract the same logical inputs produce skill_similarity 0.5
(binary cosine 2/sqrt(4*4)), experience_match 1.0, keyword_overlap 0.0
("backend"/"REST"/"Django" are not domain keywords; only
"Microservices" resolves), total 0.55. The document's 0.78/0.60/0.81
are NOT reproduced and are NOT asserted anywhere; a regression test
pins the contract-consistent outputs instead. Whether corpus-fitted IDF
(or a different keyword vocabulary) should reproduce the doc's numbers
is deferred to the integration/eval gates.

## Phase 4 Gate 3: Property-Based Correctness Testing

### Hypothesis Reproducibility Mechanism
**Status:** Implemented

**Final Decision:**
- All property tests use `derandomize=True` — a fixed deterministic
  example sequence with no example database and no OS randomness.
  This is the "fixed seed in CI" mechanism; no explicit seed is used.
- Failures reproduce via Hypothesis's printed `@reproduce_failure`
  blob, which replays the exact generated inputs deterministically.
- `hypothesis>=6.170.17` added to the `dev` dependency group only;
  no runtime dependency added.

### 10,000-Pair Sweep Semantics
**Status:** Implemented

**Final Decision:**
- "10,000 random profile/job pairs" is implemented as
  `max_examples=10_000` on a single `@given` test: 10,000 generated
  `(CandidateInput, JobInput, vectorizer)` examples through the real
  `match()`. Not 10,000 assertions — each example performs multiple
  matcher calls (~40k total invocations).
- Duplicates are permitted (Hypothesis does not guarantee uniqueness);
  documented in docs/CORRECTNESS.md rather than claimed otherwise.
- Invariants requiring constructed inputs (identical sets, guaranteed
  disjoint sets, monotonic pairs) have dedicated targeted tests; the
  sweep asserts the universally checkable invariants per pair.

### Invariant Interpretation Resolutions
**Status:** Implemented (documented in docs/CORRECTNESS.md)

**Final Decision:**
- Invariant 2 (identical skill sets -> ~1) applies to sets non-empty
  after vocabulary normalization; two inputs that both normalize to
  empty score 0.0 per the existing both-empty rule.
- Invariant 4 (monotonicity) is scoped to skills the job requires;
  adding non-required skills can decrease cosine similarity.
- Invariant 5 (experience monotonicity) is over numeric user_yoe;
  `None` is unordered and covered by boundary examples.

### DEFECT-1: cosine_similarity exceeds 1.0 — RESOLVED
**Status:** FIXED (approved by user, applied same day)

**Finding:**
- `api/matching/tfidf.py::cosine_similarity` returns
  `dot/(norm1*norm2)` unclamped; IEEE-754 rounding yields
  `1.0000000000000002` for many identical skill sets (e.g.
  `["Python","Django","React"]`), after which `match()` raises
  `ValueError` in `MatchResult.__post_init__`. 120/252 sampled
  identical combos exceeded 1.0 on this machine.
- Detected by the new property suite (7 failing tests, single root
  cause). A 10k-pair seeded diagnostic found no other invariant
  violations.
- Approved fix applied: `cosine_similarity` now returns
  `min(max(dot / (norm1 * norm2), 0.0), 1.0)` — mathematically exact
  for the non-negative TF-IDF weights used on every call path; absorbs
  only <=1-ulp FP error. Call-site audit confirmed all vectors come
  from `TfidfVectorizer.transform` (weights >= 1.0) or the uniform
  vectorizer (1.0); no negative-valued vectors are supported.
- Regression tests: `TestDefect1CosineClampRegression` in
  `api/tests/test_matching/test_properties.py`. Full suite green:
  801 passed, 3 skipped; property file 28 passed incl. complete
  10,000-pair sweep. Details in docs/CORRECTNESS.md.

## Phase 4 Gate 4: Job Vectors, Batch Scoring & Persistence

### Job Domain Keywords Storage
**Status:** Implemented

**Final Decision:**
- `Job.domain_keywords` is a `JSONField(default=list, blank=True)`
  storing canonical domain-keyword names — mirrors the existing
  `CandidateProfile.extracted_domain_keywords` convention. Kept
  separate from `JobSkill` (required skills); keywords feed only the
  `keyword_overlap` signal.
- Extraction uses the shared Phase 3A `extract_domain_keywords()` over
  title + description + requirements inside `ingestion/persistence.py`
  (`_job_domain_keywords`), so both create and update paths — and
  therefore re-ingestion — stay consistent. No second extractor.
- Backfill: `manage.py backfill_job_domain_keywords` (dry-run default,
  `--commit` to apply, `--limit`). Idempotent: deterministic extraction,
  `bulk_update` only rows whose stored list differs.

### Job Corpus Vectorizer Fitting
**Status:** Implemented

**Final Decision:**
- Per DECISIONS Gate 1: the vectorizer is fitted once per scoring run
  over the eligible job corpus (`TfidfVectorizer.fit` on each active
  job's canonical skill names, jobs ordered by id → deterministic).
  One instance is shared by the whole batch; `UNIFORM_VECTORIZER` is
  never used in the production path.
- Vectors are computed in-memory per batch (sparse dicts); no job-vector
  schema was added — corpus-fitted IDF makes ingestion-time precompute
  stale on every corpus change, so per-run fitting is the honest
  procedure for this vectorizer design.
- Refresh semantics: every `compute_matches` run refits over the
  *current* active job set, so IDF always reflects the live corpus.
  Empty corpus → `fit(())` → uniform weights, `is_corpus_fitted=False`
  (explicit, documented; scores still bounded).

### Batch Scoring Architecture
**Status:** Implemented

**Final Decision:**
- `api/matching/batch.py::score_batch` is pure Python (no Django): one
  shared vectorizer, per-pair `match()` calls, deterministic ordering
  (-total_score, job_id). Batch ≡ individual `match()` by construction;
  equivalence is test-asserted.
- `api/matching_service.py` is the only Django-aware layer: ORM
  adapters (`candidate_input_for`, `job_input_for`), eligibility
  (`is_active=True` only), vectorizer fitting, persistence.
- Eligibility: active jobs only (SPEC feed rule). No location/salary
  filtering — those are soft signals for later gates, not eligibility.

### MatchScore Persistence & Stale Protection
**Status:** Implemented

**Final Decision:**
- `base_score` = `final_score` = total score (sponsored boost excluded
  this gate); three components stored separately, quantized to 4dp.
- Upsert via `bulk_create(update_conflicts=True, unique_fields=
  ["candidate","job"])` inside `transaction.atomic` — idempotent,
  no duplicate rows, no per-field writes.
- Stale rows: after upsert, the candidate's MatchScore rows for jobs
  outside the eligible set are deleted in the same transaction.
- Stale-task protection: input fingerprint (profile.updated_at,
  experience, keywords, skill names, eligible job ids) verified inside
  the transaction under `select_for_update` on the profile row;
  mismatch → status "stale", zero writes. Overlapping executions
  serialize on the row lock and recompute current state.
- No public/admin write path added; existing protections untouched.

### compute_matches Task
**Status:** Implemented

**Final Decision:**
- `api.tasks.compute_matches(candidate_id)` on `match_queue`,
  bind=True, max_retries=3, backoff — same conventions as
  `parse_resume_task`. Validates candidate existence (missing →
  "skipped"), delegates all logic to `matching_service`, retries on
  unexpected exceptions. Eager-mode Celery used in tests; no real
  broker exercised.

---

## Phase 4 Gate 5 — Redis Caching and Cache Invalidation

### Cache Key Schema and TTLs
**Status:** Implemented

**Final Decision:**
- `match:{candidate_id}:{job_id}` — one persisted `MatchScore`
  (TTL 24h). `candidate_id` is the `CandidateProfile` id, the same
  identifier `MatchScore.candidate` and `compute_matches` use.
- `match:{candidate_id}:top50` — top-50 ranked `{job_id, scores}`
  (TTL 24h), ordered `final_score` desc, `job_id` asc (same ordering
  as `score_batch` and the `top_match_scores` DB fallback).
- `jobs:list:{filter_hash}` — one canonical job-list page (TTL 1h).
  `filter_hash` = SHA-256 of canonical JSON `{filters, ordering, page,
  page_size}`; dict keys sorted, list values order-normalized, so
  equivalent filter combinations always hash identically and every
  result-affecting dimension (filters + pagination + ordering) is in
  the identity.
- TTLs are centralized constants in `api/cache_service.py`
  (`MATCH_ENTRY_TTL`, `TOP50_TTL`, `JOBS_LIST_TTL`,
  `GENERATION_TTL`) — no magic numbers elsewhere.
- No additional cache families were added (no company-list cache, per
  the gate scope).

### Serialization Format
**Status:** Implemented

**Final Decision:**
- Values are UTF-8 JSON envelopes `{"v": 1, "gen": ..., "data": ...}`
  stored through the Django cache backend (RedisCache in deployment,
  locmem in tests). `v` is a payload version for forward compatibility.
- Match payloads embed `gen: {"c": <candidate gen>, "j": <job gen>}`;
  job-list payloads embed `gen: <jobs-list gen>`.
- Score components are stored as decimal strings (MatchScore
  precision is preserved exactly; no float rounding).
- Malformed JSON, wrong version, wrong-shaped `data`, or stale
  generations all decode to a cache miss — never an exception.

### Cache Service Architecture
**Status:** Implemented

**Final Decision:**
- Single module `api/cache_service.py` owns ALL key construction,
  serialization, TTLs, and generation counters — no other module
  builds these keys (the old `match:scores:candidate:{id}` stub key
  is gone).
- Uses the existing `django.core.cache` backend/connection
  (`CACHES["default"]` → Redis DB 1); no second pool or client.
- Operations: `get/set` for match scores and top-50,
  `store_match_results` (post-commit batch populate),
  `jobs_list_filter_hash`/`get_jobs_list`/`set_jobs_list`/
  `set_jobs_list_with_generation`, and the invalidation functions
  below. No generic caching framework, no `KEYS`/`SCAN` anywhere.

### Generation-Based Invalidation (race protection)
**Status:** Implemented

**Final Decision:**
- Delete-only invalidation was rejected: a request that read
  PostgreSQL before a mutation could write its stale result into Redis
  AFTER the delete, resurrecting stale data.
- Instead, monotonic counters (Redis `INCR` via Django cache,
  30-day TTL refreshed on bump):
  - `match:cgen:{candidate_id}` — bumped by candidate mutations.
  - `match:jgen` — bumped by job mutations; embedded in EVERY match
    payload, so any job insert/content-update/deactivation
    conservatively invalidates all candidates' match caches.
  - `match:epoch:{candidate_id}` — bumped INSIDE the scoring
    transaction by every successful `compute_and_persist_matches`
    run. Scoring runs serialize on the profile row lock, so epoch
    order equals commit order; `store_match_results` stamps payloads
    with the epoch returned by `advance_score_epoch` and skips the
    write entirely if the epoch (or either generation) has already
    moved on — an older overlapping run can neither overwrite nor
    leave servable a newer run's cache contents.
  - `jobs:list:gen` — bumped by the same job mutations.
- Writers capture generations BEFORE reading PostgreSQL
  (`capture_match_generations`, `jobs_list_generation_snapshot`) and
  stamp payloads with them. An invalidation landing mid-read produces
  a payload whose counters no longer match — readers treat it as a
  miss. `store_match_results` and `set_jobs_list_with_generation`
  additionally re-verify counters immediately before writing and
  skip superseded fills.
- Invalidation = `INCR` only; old payloads expire via TTL. There is
  no delete window and no unbounded key enumeration.

### Invalidation Coverage
**Status:** Implemented

**Final Decision:**
- Candidate side: `invalidate_matching_caches(candidate_id)`
  (resume/services.py) now bumps `match:cgen:{id}`. Existing callers
  cover every current scoring-input mutation path: resume extraction
  persist (parse_resume_task), GitHub sync persist
  (sync_github_profile_task), and GitHub disconnect
  (GitHubConnectionView.delete). Manual `link_skill` callers (seed
  command, tests) do not invalidate — documented limitation; the
  Phase 5 profile APIs must call the same hook.
- Job side: `bulk_upsert_jobs` calls `invalidate_job_caches()` after
  commit when `jobs_created > 0` or `jobs_updated > 0` (content-hash
  changes only; `last_seen_at`-only touches do NOT invalidate).
  `backfill_job_domain_keywords --commit` invalidates likewise
  (domain_keywords feed list filters and keyword_overlap).
- Job deactivation: NO production path sets `is_active=False` yet
  (admin is fully read-only; `consecutive_misses` logic is unimplemented).
  When it lands it MUST call `invalidate_job_caches()` — recorded as
  a requirement, not silently assumed.
- Successful `compute_and_persist_matches` runs POPULATE the caches
  (they are refreshes, not invalidations). "stale"/failed runs write
  nothing. Overlapping-run fencing: each successful run advances
  `match:epoch:{id}` inside its locked transaction; post-commit cache
  writes are stamped with that epoch and skipped if a newer epoch (or
  any invalidation) has landed — commit order, not write order,
  determines which payload is servable.

### Match Cache Integration
**Status:** Implemented

**Final Decision:**
- `compute_and_persist_matches` captures match generations before the
  scoring transaction, advances the score epoch inside it (under the
  profile row lock), and after the `transaction.atomic` block commits,
  `store_match_results` writes one `match:{uid}:{jid}` per persisted
  row plus `match:{uid}:top50` — values taken from the persisted
  `MatchScore` rows, never recomputed. The write is fenced: it is
  skipped unless candidate gen, job gen, and epoch all still match
  this run's stamps.
- Cache misses fall back to PostgreSQL via `match_score_for` /
  `top_match_scores` helpers (top-N ordering: `final_score` desc,
  `job_id` asc — identical to batch ordering).
- Scoring formula, vectorizer, weights, and MatchScore schema are
  unchanged; Gate 1–4 semantics preserved (all prior tests pass).

### Job-List Cache Integration Boundary
**Status:** Implemented (layer only — no endpoint exists yet)

**Final Decision:**
- No jobs-list API exists (Phase 5 scope). The reusable caching layer
  (`jobs_list_filter_hash`, `get/set_jobs_list`, generation snapshot +
  stamped write) is implemented and tested — it is a layer, NOT an
  operationally integrated endpoint; Phase 5 owns the endpoint and
  MUST call `jobs_list_generation_snapshot()` BEFORE its DB query and
  `set_jobs_list_with_generation()` after (which re-verifies the
  generation immediately before writing). Only non-user-specific,
  JSON-serializable page payloads may be stored under `jobs:list:*`.

### Redis Outage Behavior
**Status:** Implemented

**Final Decision:**
- Every cache operation catches backend errors: reads → miss,
  writes → logged warning + False, invalidation → logged error +
  no-op. Callers never see Redis exceptions; DB transactions are
  unaffected.
- Invalidation failure means stale entries live until TTL (≤24h) —
  logged at ERROR so it is detectable; recovery is TTL expiry, no
  manual repair path exists yet.
- Malformed/foreign payloads decode to misses. No sensitive candidate
  data is logged (keys contain only ids; payloads are never logged).

### Consistency Guarantees and Limitations
**Status:** Implemented

**Final Decision:**
- Bounded staleness, precisely: invalidation is NOT atomic with the
  DB commit (Redis and PostgreSQL share no transaction). A fill that
  read pre-commit data and writes after commit but before the
  generation INCR yields a payload stamped with the still-current
  generation — servable until the INCR lands (the invalidation call
  immediately follows the commit in the same task; typically
  sub-second). "Stale data can never be served" is NOT claimed.
- Invalidation failure: the INCR is logged at ERROR and entries live
  until TTL (≤24h match / 1h job-list). During a FULL Redis outage
  reads also fail → misses → DB fallback, so outage-correlated
  invalidation failure cannot serve stale data; a partial failure
  (reads/writes work, INCR fails) is bounded by TTL only.
- Limitations: (a) job-side invalidation is global — one job change
  misses every candidate's match cache (chosen over unbounded
  SCAN/KEYS); (b) generation/epoch counters depend on Redis
  availability — during an outage reads degrade to misses,
  invalidations to no-ops, epoch advance to -1 (payloads become
  misses); (c) `match_score_for`/`top_match_scores` are DB fallbacks
  for the future endpoint — no read API exists yet; (d) direct ORM
  writes bypassing `bulk_upsert_jobs`/`invalidate_job_caches` or the
  candidate invalidation hook (future deactivation, expiration,
  admin, profile-edit paths) MUST call the hooks explicitly — there
  is no model signal; (e) check-then-write counter verification is
  not atomic — a mutation landing in the residual microsecond window
  can produce a payload readers reject as a miss (safe direction).
- Real Redis is UNVERIFIED on this machine (no server running):
  locmem tests and mocked `RedisError` cover logic, not real `INCR`/
  `touch`/conn-pool concurrency. Deployment verification item:
  exercise invalidation and overlapping `compute_matches` runs
  against the compose Redis before relying on the latency bounds
  above.

---

## Phase 4 Gate 7: Sponsored Ranking

### Sponsored Boost Eligibility and Threshold
**Status:** Implemented (threshold APPROVED by stakeholder at Gate 7 kickoff)

**Final Decision:**
- A job receives a sponsored boost only when ALL of the following hold:
  `Job.is_sponsored` is true, `Job.sponsored_boost` is a finite Decimal
  in `[0.0, 0.15]`, and the candidate-specific `base_score >= 0.40`
  (inclusive — approved over the SPEC's proposed strict `> 0.40`).
- `final_score = min(base_score + sponsored_boost, 1.0)`, quantized to
  4 decimal places like every other persisted score.
- Missing or invalid sponsorship data fails safe: `None`, non-finite,
  negative, or `> 0.15` boost values contribute `0.0` — they can never
  produce a boost and never raise during scoring.
- `base_score` and all three component scores are computed by the
  unmodified organic engine and persisted untouched; sponsorship is
  applied only when writing `final_score` in
  `matching_service._persist_scores`. The organic matching formula,
  batch scorer, and eval path are unchanged.

**Reasoning:**
- Separating relevance (`base_score`) from monetization (`final_score`)
  preserves candidate trust; the displayed match percentage remains the
  honest organic score.
- The threshold prevents boosts from manufacturing matches for
  low-relevance jobs; the inclusive `>=` boundary was chosen by
  stakeholder approval.
- Fail-safe handling of malformed boost data keeps a bad admin entry
  from corrupting rankings.

**Alternatives Considered:**
- Strict `> 0.40`: rejected in favor of inclusive `>=` (approved).
- Boost applied inside the pure matching engine: rejected — the engine
  has no job-model access and must stay sponsorship-blind.
- Model-level `validators` on `sponsored_boost`: deferred — invalid
  values already fail safe at scoring; adding validators would create a
  migration for no behavioral gain.

---

### Sponsored Placement Cap and Tie-Breaking
**Status:** Implemented (cap APPROVED by stakeholder at Gate 7 kickoff)

**Final Decision:**
- Cap: at most `2` sponsored entries within the first `10` positions
  of the ranked list (`api.sponsorship.SPONSORED_RANK_CAP` /
  `SPONSORED_RANK_WINDOW` — constants in `api/sponsorship.py`).
  STRICT, approved at remediation: the cap holds for every input size,
  including feeds smaller than the window.
- Enforcement: `rank_with_sponsored_cap` sorts by
  `(-final_score, job_id)`, then defers sponsored entries beyond the
  cap to position `WINDOW + 1` onward, preserving relative order. The
  same function orders both the DB fallback (`top_match_scores`) and
  the top-50 cache payload, so cached and DB rankings agree.
- Small-feed rule (strict): when fewer than `WINDOW` non-deferred
  entries exist, excess sponsored entries cannot be demoted beyond
  position 10, so they are EXCLUDED from the returned ranking rather
  than allowed to violate the cap. Exclusion is a ranking-window rule
  only — `MatchScore` rows and per-job cache entries are unaffected.
- Tie-break: `final_score` descending, `job_id` ascending — the
  pre-existing deterministic rule, kept unchanged. SPEC's
  posted-date-newest-first tie-break and "sponsorship tier" ordering
  were explicitly NOT adopted: no tier field exists, `posted_date` is
  nullable, and changing the established ordering would alter Gate 4/5
  behavior. Recorded here as the authoritative deviation.
- Documented limitation (removed at remediation): the cap previously
  degraded to best-effort on small feeds; it is now strict — excess
  sponsored entries are excluded from the visible ranking window when
  they cannot be demoted past position 10.

**Reasoning:**
- The cap bounds sponsored density in the visible feed without hiding
  matches entirely.
- Keeping `job_id` tie-break preserves determinism and all existing
  ordering guarantees/tests.

---

### Sponsorship Data Edit Path and Cache Invalidation
**Status:** Implemented

**Final Decision:**
- `JobAdmin.has_change_permission` now returns `True`, but every field
  except `is_sponsored` and `sponsored_boost` remains in
  `readonly_fields` — the admin change form can only submit the two
  sponsorship fields. `has_add_permission`/`has_delete_permission`
  remain `False`: the ingestion-only job-creation invariant is
  preserved (sponsorship edits are metadata, not job creation, and no
  content field is editable).
- `JobAdmin.save_model` calls `cache_service.invalidate_job_caches()`
  after commit-relevant save when either sponsorship field changed —
  the same job-side invalidation the ingestion pipeline uses, since a
  sponsorship edit changes `final_score` for every matched candidate.
- `MatchScore` rows refresh on each candidate's next `compute_matches`
  run — identical semantics to job content updates today.
- `store_match_results` gained a REQUIRED `sponsored_job_ids`
  parameter (no default) so no caller can silently serialize sponsored
  jobs as organic; every cached score payload now carries
  `is_sponsored`, and the top-50 ordering applies the cap. MatchScore
  itself is not denormalized — `is_sponsored` is reachable via the job
  FK and supplied to the cache by the scoring run.
- No payment processing, billing, subscriptions, advertiser dashboard,
  or public/API sponsorship endpoint was added — none is required by
  the playbook gate.

**Known Limitations:**
- `seed_dev_data.py` previously wrote a synthetic `final_score =
  base + 0.05` for every dev row; it now calls the shared
  `sponsorship.final_score()` so non-sponsored seeds get
  `final_score == base_score` and any future sponsored seed uses the
  approved rule — no duplicated formula.
- There is no matched-jobs API yet; `is_sponsored` is exposed in cache
  payloads and via `MatchScore.job` for the future endpoint (later
  gate).
- Sponsorship edits do not trigger per-candidate recomputation; scores
  refresh on the next `compute_matches` run (same as content updates).

---

## Phase 4 Gate 8: Embedding Matcher v1 Experiment

**Status:** Implemented as experiment; decision = DO NOT SHIP (retain TF-IDF)

**Final Decision:**
- Implemented `api/matching/embeddings/` as an isolated, opt-in
  experiment: `sentence-transformers/all-MiniLM-L6-v2` on CPU (dim 384),
  mean-pooled per canonical skill, L2-normalized, cosine similarity,
  clamped to [0,1]. Same 0.50/0.30/0.20 formula — only the
  `skill_similarity` signal changes (`match_v1`/`score_batch_v1`).
- Feature flag `MATCHER_SKILL_SIGNAL` (env, default `"tfidf"`) selects
  the skill signal in `matching_service.score_candidate_for_jobs`;
  `MATCHER_EMBEDDING_MODEL` overrides the model name. Invalid values
  raise `ImproperlyConfigured` at settings load. The embedding model
  loads lazily — torch/sentence-transformers are imported and weights
  fetched only when the flag selects `"embedding"`.
- **The TF-IDF matcher remains the production/default matcher.** No
  change to the v0 formula, weights, organic scoring, sponsorship, or
  cache semantics. Default path verified to import no embedding
  dependencies.
- **Playbook descope (approved):** the playbook's "store job embeddings
  at ingestion, versioned by model name; compute user embeddings on
  profile change" was NOT implemented — gate constraints forbid
  persisting vectors, migrations, and ingestion/Celery changes.
  `SkillEmbeddingIndex.fit()` is the in-memory per-run analogue.
- **Measured outcome (golden set, identical pairs/labels):**
  P@5 0.92→0.86, P@10 0.86→0.80, nDCG@10 0.9498→0.9093, MRR 1.0→1.0 —
  embeddings are worse on every quality metric, at ~7x scoring cost,
  ~0.5 GB RSS per model-loading process, and ~745 MB of new
  dependencies. See `docs/EMBEDDING_EXPERIMENT.md` for full results,
  per-candidate analysis, and benchmark numbers.
- v1 retained behind the disabled-by-default flag and in the
  eval/bench harness only. Any future migration requires persisted
  versioned embeddings, human-labeled re-evaluation, and a new
  decision.

**Alternatives Considered:**
- Paid/hosted embedding API: rejected (mandatory paid dependency,
  network calls, candidate-data egress).
- Deterministic offline embedder only: rejected for the experiment
  (playbook specifies the real model); retained as the test fake.
- Max-pool / per-skill-max similarity instead of mean-pool: noted as
  the most promising v1 variant (mean-pooling diluted rare
  discriminative skills, e.g. c04_vlsi_embedded) but NOT implemented —
  out of scope for this gate; requires its own evaluation.
- Hybrid TF-IDF+embedding score: not evaluated; would need weight
  tuning against the golden set (risk of overfitting rubric labels).

**Consequences:**
- New runtime deps: sentence-transformers, torch (CPU), transformers,
  scikit-learn, scipy (~745 MB site-packages). Only loaded on the
  opt-in path.
- New env vars documented in `.env.example`.
- `compute_and_persist_matches` outcome dict gains `skill_signal` and,
  on the embedding path, `embedding_model`/`embedding_dimension`.
- `eval.runner` gained `eligible_jobs_for`/`evaluate_results` helpers
  (behavior-preserving refactor); `eval/embedding_runner.py` is the
  experiment entry point; `bench/embeddings.py` is the perf suite.

---

## Phase 4.1: Post-Audit Hardening and Audit Remediation

**Status:** Implemented (audit findings F2–F6); F1 trigger design proposed, pending approval

### Premium/Priority Matching Path — Deferred

**Decision:** The playbook's "Premium users use a priority path" matching
requirement is deferred until Subscription and monetization are
implemented (post-MVP). No priority queue, tiered worker, or paid-tier
matching behavior exists or is implied by Phase 4/4.1 code.

**Rationale:** There is no Subscription model, billing, or entitlement
system yet; building a priority path now would be dead code against an
undefined contract. When monetization lands, the priority mechanism
should be designed against the then-current Celery topology (likely a
dedicated queue or worker priority, decided at that time).

### Benchmark Documentation — PERFORMANCE_NOTES.md Accepted

**Decision:** `docs/PERFORMANCE_NOTES.md` is the accepted benchmark
record for Phase 4. The playbook's proposed `docs/BENCHMARKS.md` was not
created separately; PERFORMANCE_NOTES.md already carries the measured
batch/cache/persistence/embedding numbers with methodology and
caveats.

**Rationale:** One canonical performance document avoids drift between
two files recording the same measurements. Future benchmark work
(Gate-6-style suites, Phase 5 feed latency) extends
PERFORMANCE_NOTES.md rather than reviving BENCHMARKS.md.

### Golden Evaluation Label Review Status

**Decision:** Golden-set labels in `backend/eval/` remain
machine-generated from the documented rubric. They have NOT been
independently human-reviewed. EVAL.md metrics (P@5 0.92, P@10 0.86,
nDCG@10 0.9498, MRR 1.0) measure agreement with the rubric, not
real-world matching quality.

**Rationale:** Human review requires domain reviewers and is scheduled
as a follow-up before any quality claim is made externally. Label
edits are forbidden without a new decision record because the eval
harness's value depends on label stability.

### F1 Matching Trigger Architecture — Proposed (pending approval)

**Status:** Proposal only — NOT implemented in Phase 4.1.

**Problem:** Nothing enqueues `compute_matches`; MatchScore rows are
only produced by manual dispatch.

**Proposed design:**

1. **Job-ingestion trigger.** After `bulk_upsert_jobs` commits inside
   `ingest_source_task` (and equivalently after the locked
   `ingest_jobs` command path), enqueue a new
   `recompute_affected_matches` task on `match_queue` carrying the set
   of candidate ids is NOT knowable at ingestion time — instead the
   task recomputes candidates whose cached/last-known top-50 could be
   affected. v0 simplification: a periodic Beat sweep
   (`recompute_all_matches`, e.g. every N minutes, chunked by
   candidate id ranges with the existing per-candidate profile lock)
   plus an on-ingestion "dirty" marker.
2. **Dirty-marker approach (preferred v0):** ingestion sets
   `match:dirty` (Redis set or DB flag) when it creates/updates jobs;
   a Beat task drains the marker and dispatches `compute_matches` per
   candidate in bounded batches. This avoids fan-out to every
   candidate on every ingestion and coalesces bursts.
3. **Profile-change trigger.** Resume/GSS evidence writes
   (`link_skill`, profile field updates) already invalidate
   `match:cgen`; extend those same service-layer points to enqueue
   `compute_matches(candidate_id)` post-commit. Admin paths now
   invalidate generations (Phase 4.1) — they should also enqueue, or
   rely on the sweep.
4. **Transaction/commit safety:** dispatch only after the writing
   transaction commits (`transaction.on_commit`), matching the
   existing post-commit fenced cache-write pattern.
5. **Duplicate suppression:** `compute_matches` already serializes
   per candidate via the profile row lock and re-checks the input
   fingerprint inside the lock; duplicate enqueues degrade to no-op
   recomputes. A per-candidate debounce key (short TTL) can cheaply
   collapse bursts.
6. **Stale-task safety:** unchanged — fingerprint + score epoch +
   matcher identity fencing already prevents obsolete runs from
   publishing stale scores; trigger work must not bypass
   `compute_and_persist_matches`.
7. **Reconciliation:** the periodic sweep doubles as reconciliation
   for missed triggers (Redis loss, task drops), bounding staleness
   to the sweep interval.
8. **Failures/retries:** reuse Celery retry semantics; dirty markers
   persist until drained so failed dispatches are retried by the next
   sweep.

**Open questions for approval:** sweep interval; whether ingestion
should enqueue per-candidate immediately for small candidate counts;
whether admin mutations enqueue or rely on the sweep.

---

## Phase 4.2: Durable Matching Triggers and Reconciliation

**Status:** Implemented

### F1 Correction — Database-Backed Work State (approved design)

**Decision:** Matching-trigger work is recorded in two new PostgreSQL
tables (`match_corpus_state`, `match_candidate_work`) as the sole source
of truth. Redis/Celery provide only fast wakeups; every committed
matching-relevant change writes durable dirty state inside the same
transaction (or immediately after, for autocommit admin paths) BEFORE
any task dispatch is attempted. Dispatch uses `transaction.on_commit`;
if the broker publish fails, the durable row survives and the periodic
reconciliation sweep recovers it.

**Rationale:** The Phase 4.1 proposal used a Redis dirty marker plus
`on_commit` dispatch. Both can lose work: a Redis flush/restart drops
the marker, and `on_commit` publication fails silently when the broker
is down after the DB commit. A DB row cannot be lost by either failure
mode, so recovery never depends on Redis or broker availability.

**Alternatives considered:**
- Redis dirty set + sweep: rejected — Redis is explicitly disposable in
  this codebase (cache_service degrades to misses); it cannot hold the
  only copy of pending work.
- Celery ETA/countdown per candidate: rejected — unbounded task fan-out
  on corpus changes and no durable record if publish fails.
- Generic job-queue framework (e.g., django-db-gevent queues): rejected
  as over-engineered; two small purpose-built tables suffice.

### Work Model and Claim/Ack Semantics

**`MatchCorpusState` (singleton, pk=1):**
- `generation`: incremented on every matching-relevant job-corpus mark.
- `drained_generation`: last generation whose full candidate pass
  completed. Dirty iff `generation > drained_generation`.
- `pass_generation`/`cursor`: in-progress drain pass state; `cursor` is
  the last `CandidateProfile.id` processed, giving bounded resumable
  batches across task invocations.
- `claim_token`/`claim_expires_at`: per-batch mutex so concurrent drain
  workers cannot process the same batch; expiry (10 min) recovers
  crashed workers.

**`CandidateMatchWork` (one row per candidate, unique on `candidate`):**
- `generation`/`acked_generation`: same monotonic-counter pattern;
  dirty iff `generation > acked_generation`. Every mark MUST bump
  `generation` — that is what prevents an older in-flight worker from
  acknowledging newer work.
- `claimed_generation`/`claim_token`/`claim_expires_at`: claim fields;
  ack writes `acked_generation = claimed_generation`, so a mark that
  lands mid-compute leaves the row dirty.
- `attempts`/`last_error`: observability for failed recomputes; failed
  rows stay dirty and are retried by later drains/sweeps (no attempt
  cap — reconciliation is the retry mechanism).

**Matching-relevant change detection:**
- Job side: `bulk_upsert_jobs` computes a per-job matching signature
  (`experience_min/max_years`, `domain_keywords`, JobSkill name set,
  `is_active`, `is_sponsored`, `sponsored_boost`). Corpus is marked
  dirty only when the signature actually changes (or a job is created).
  Same-hash re-ingestion and `last_seen_at`-only touches create no work.
  Skill-only `JobSkill` changes on unchanged-hash jobs DO mark dirty —
  this also fixes a pre-existing gap where such changes skipped cache
  invalidation entirely.
- Candidate side: marks fire only when the merged `CandidateSkill`
  name set or the profile's matching fields
  (`extracted_domain_keywords`, `total_experience_years`) actually
  change. Evidence `detail` payloads and `proficiency` are not matcher
  inputs and do not trigger work.

**Trigger points:** `bulk_upsert_jobs` (ingestion task + `ingest_jobs`
command + seed), `retag_skills`, `backfill_job_domain_keywords`,
`JobAdmin` sponsorship edits, `api.evidence.link_skill` /
`replace_source_evidence` / `remove_source_evidence` (resume parse,
GitHub sync/disconnect, manual links, seed),
`resume.services.persist_resume_extraction`,
`CandidateProfileAdmin` matching-field edits, `WorkExperienceAdmin`
save/delete (conservative — consistent with Phase 4.1 cache
invalidation even though the matcher reads only
`total_experience_years`).

**Profile creation is always matching work.** Every production
`CandidateProfile` creation path marks the new candidate dirty, even
when the profile has no resume or skills and the corpus is clean:
`RegisterView` signup, `CandidateProfileAdmin` add (`change=False` —
cache invalidation is still skipped since a new pk has no cached
matches), `seed_dev_data` (`profile_created` only, so re-runs do not
re-mark), and the lazy `get_or_create` fallbacks in
`api/resume/views._get_profile` and `api/github/views._get_profile`
(for users without a profile, e.g. shell-created accounts). Rationale:
"a candidate exists ⇒ eventually scored" is an explicit invariant, not
an emergent property of later mutations; the corpus drain would cover
new profiles anyway, but candidate-specific work guarantees scoring
even if the corpus never changes again.

### Celery Orchestration

- `api.tasks.drain_match_work` (queue `match_queue`): single bounded
  entry point. Each invocation processes up to
  `MATCH_DRAIN_MAX_BATCHES` iterations of (candidate-work batch +
  corpus batch), then self-continues via `apply_async` only while
  durable work remains. No per-candidate task fan-out; scoring always
  goes through `compute_and_persist_matches`, preserving fingerprint,
  score-epoch, matcher-identity, and persistence fencing.
- Candidate rows are claimed under `select_for_update`
  (`skip_locked` on PostgreSQL; plain `select_for_update` elsewhere;
  no-op on SQLite) so two workers cannot process the same row.
- A `"stale"` scoring outcome releases the claim WITHOUT acking — the
  row stays dirty for the next pass. `"completed"` acks only the
  generation that was claimed.
- Corpus pass completion is acknowledged only when
  `generation == pass_generation` at finalize time inside the row
  lock; a generation bump mid-pass starts a fresh pass instead of
  clearing newer work.

### Periodic Reconciliation

- `drain_match_work` is registered as a `PeriodicTask` (django-celery-beat
  `DatabaseScheduler`, already the project scheduler) every **300
  seconds** via data migration. Rationale: bounds worst-case staleness
  after a missed/lost dispatch to ~5 minutes while costing ~3 cheap
  queries per clean run; the interval is a `PeriodicTask` row editable
  in Django admin without a deploy.
- The sweep reads only durable DB state, is idempotent, coexists with
  immediate `on_commit` dispatch, and is the recovery path for broker,
  Redis, or worker loss.

### Guarantees and Non-Guarantees

- Guaranteed: a committed matching-relevant change is never permanently
  lost (durable row); work is processed at-least-once; stale scoring
  results cannot ack newer generations; batches are bounded.
- NOT guaranteed: exactly-once execution (duplicate computes are
  possible and harmless — matching is idempotent); immediate dispatch
  when the broker is down (bounded by sweep interval); a hard cap on
  retries for a permanently failing candidate (it stays dirty and is
  retried each sweep — visible via `attempts`/`last_error`).

## Phase 5A: Candidate Job Discovery and Match Feed API

**Status:** Implemented

### Endpoint Set and Authentication

**Decision:** Four endpoints under `/api/`, all `IsAuthenticated` via the
existing `CookieOrBearerJWTAuthentication` (cookie for browsers, Bearer
for non-browser clients). No public/anonymous job browsing — SPEC lists
job-feed access as a candidate permission and the project default is
`IsAuthenticated`.

- `GET /api/jobs/` — paginated eligible-job discovery.
- `GET /api/jobs/{id}/` — single active job detail.
- `POST /api/jobs/{id}/apply/` — record `ApplicationClick`, return the
  ingested `application_url` (SPEC Application Flow; included in 5A per
  product decision).
- `GET /api/me/matches/` — ranked match feed with `status` envelope.
- `GET /api/me/matches/{job_id}/` — match explanation + job detail.

Paths follow the existing flat `/api/` convention (`auth/`, `resumes/`,
`profile/`); `me/` mirrors the "current candidate" convention used by
`profile/github/`.

### Job Discovery Filters and Ordering

**Decision:** Filters implemented only where schema data is reliable:
`q` (title/description/requirements icontains), `company`, `location`
(icontains), `remote_type`, `role_type` (exact enums), `skills`
(comma-separated aliases resolved through the fixed skills dictionary to
canonical names; ANY-match via `JobSkill`), `min_experience_years`
(jobs with NULL or ≤ minimum), `salary_min`/`salary_max` (range-overlap
semantics with NULL salary treated as unbounded; currency not compared —
documented limitation). Ordering is fixed: `posted_date` DESC NULLS
LAST, `id` ASC — deterministic across pages; no client-chosen ordering
in this phase.

### Pagination

**Decision:** Hand-rolled bounded pagination mirroring the DRF
`PageNumberPagination` envelope (`count`/`next`/`previous`/`results`).
`page` must be ≥1 (invalid → page 1), `page_size` defaults 20 and is
clamped to [1,50]. Out-of-range pages return empty results, not errors.
Match feed paginates the top-50 ranked list (page_size ≤ 50).

### Match Feed Semantics

**Decision:** The feed NEVER computes scores in the request path. It
reads `match:{uid}:top50` via `cache_service.get_top50_matches` and
falls back to `matching_service.top_match_scores` (which applies
`sponsorship.rank_with_sponsored_cap` identically). Both paths are
re-filtered on `job__is_active` at read time so inactive jobs cannot
leak through cache or undeleted `MatchScore` rows. Response adds
`status: "ready"|"pending"` derived from `CandidateMatchWork` dirtiness
(`generation > acked_generation`) — a well-defined pending signal
without synchronous scoring.

### Sponsorship Presentation

**Decision:** Feed items expose `is_sponsored` and `match_percentage`
(= `base_score × 100`, organic only). Match detail exposes
`sponsorship.{is_sponsored, boost, boost_applied}` where `boost` is the
job's configured `sponsored_boost` value and `boost_applied` is computed
by `sponsorship.effective_boost` (same eligibility rules as scoring).
`final_score` is not displayed (SPEC: ranking score is for sorting, not
display). No sponsorship control is writable by candidates; no new
sponsorship fields were added — no schema change, no migration.

### Match Explanations

**Decision:** `match.components[]` exposes the stored
`skill_similarity`/`experience_match`/`keyword_overlap` values verbatim
with weights (0.50/0.30/0.20) and `available` flags; NULL components are
reported unavailable rather than fabricated. The API makes no claim that
a candidate possesses any skill and does not infer proficiency. Match
detail returns 404 for missing/inactive/cross-candidate matches
identically.

### Application Clicks

**Decision:** `POST /api/jobs/{id}/apply/` records `ApplicationClick`
(candidate from auth, job, IP, user-agent) and returns
`{"application_url": ...}`. Repeated clicks allowed per SPEC; per-user
throttle scope `job_apply` (default `30/hour`,
`JOB_APPLY_THROTTLE_RATE`). The Job row is never mutated. Click
analytics beyond the record itself remain out of scope.

### Caching

**Decision:** Job discovery uses the existing `jobs:list:{filter_hash}`
family exactly as the Gate-5 contract requires:
`jobs_list_generation_snapshot()` before the DB read,
`set_jobs_list_with_generation()` after; only non-user-specific,
JSON-safe page payloads (`count` + serialized results) are stored.
Match feed uses the existing `match:{uid}:top50` / per-score entries
with generation + score-epoch + matcher-identity fencing. No second
cache system was introduced.

### Alternatives Considered and Rejected

- **DRF serializers/viewsets:** rejected — the codebase hand-rolls
  response dicts in APIView classes (`resume/views.py`,
  `github/views.py`); serializers would add a second convention.
- **Public job discovery:** rejected — SPEC grants feed access to
  candidates; anonymous browsing would need a new throttle scope and
  expands exposure without product justification.
- **Computing missing scores on read:** rejected — unbounded synchronous
  matching in a request path violates Phase 4.2 durability design; the
  `pending` status flag communicates the state honestly instead.
- **Client-selectable ordering/filter hash on raw params:** rejected —
  only validated canonical filters enter `jobs_list_filter_hash`, so
  alias/format variants of the same query share one cache entry.

## Phase 5B: Candidate-Facing React Frontend

### Frontend Stack

**Decision:** Greenfield Vite + React 18 + TypeScript SPA in `frontend/`
(React Router 7, TanStack Query 5, hand-rolled CSS, Vitest + Testing
Library). No prior frontend existed (`frontend/` held only a README).

**Rationale:** Matches the SPEC's React/React Query direction; boring,
widely-supported tooling; no backend changes required.

### API Transport and CSRF

**Decision:** Centralized `fetch` client (`src/api/client.ts`) with
`credentials: "include"`, `X-CSRFToken` header sourced from the
`csrftoken` cookie on unsafe methods, and a single-flight silent refresh
(`POST /api/auth/cookie/refresh/`) followed by one retry on 401.
`VITE_API_BASE_URL` defaults to same-origin; the Vite dev server proxies
`/api` to the backend (`VITE_API_PROXY_TARGET`, default
`http://localhost:8000`).

**Rationale:** Decision 8 cookie transport + Django CSRF requires the
header; the backend has no CORS configuration, so the dev proxy keeps
requests same-origin (cookies and CSRF work unchanged). Production must
serve the SPA same-origin as the API or add CORS later — flagged, not
silently worked around.

### Session State Without `/api/me/`

**Decision:** The backend exposes no "who am I" endpoint. The client
probes an authenticated endpoint (`GET /api/me/matches/`) on load; a 401
after the refresh attempt means anonymous → redirect to `/login`. No
user identity is stored client-side beyond React state.

**Rationale:** Adding `/api/me/` would be a new backend endpoint, which
Phase 5B forbids without approval. The probe reuses an existing
contract and doubles as the refresh trigger.

### Registration Does Not Auto-Login

**Decision:** `POST /api/auth/register/` returns the user object but sets
no cookies; the register page redirects to `/login` after success.

**Rationale:** Matches backend behavior exactly; no invented session
semantics.

### Match Feed Polling

**Decision:** While `status === "pending"`, the feed refetches every 30s
via React Query `refetchInterval`; polling pauses when the tab is hidden
and stops on unmount/navigation. No other polling exists.

**Rationale:** Conservative interval per phase spec; pending is expected
to be short-lived (Phase 4.2 drain).

### Apply Flow

**Decision:** Apply is a two-step inline confirmation → `POST
/api/jobs/{id}/apply/` → `window.open(application_url, "_blank",
"noopener,noreferrer")`. The URL always comes from the backend response,
never the job payload. UI copy states explicitly that MatchHire records
an outbound click and the application is submitted on the company's
site.

**Rationale:** SPEC application flow; prevents accidental submissions and
preserves the official destination.

### Pre-existing Backend Defect Found (not fixed — out of scope)

`api/migrations/0012_matchwork_and_drain_schedule.py` depends on
`django_celery_beat` migration
`0015_alter_clockedschedule_id_alter_crontabschedule_id_and_more`, which
no released django-celery-beat version ships (2.1.0 lockfile tops out at
0014; latest release 2.9.0 names it differently and requires
Django < 6.1 while the lockfile pins Django 6.1.2). `manage.py migrate`
fails on a clean database. The dev database only works because it was
migrated under a different dependency state. Needs a backend-phase
decision (fix migration dependency or pin/adjust dependency).

## Phase 4.3: Migration Compatibility and Clean Database Reproducibility

### Root Cause

`api/migrations/0012_matchwork_and_drain_schedule.py` depended on
`django_celery_beat` migration
`0015_alter_clockedschedule_id_alter_crontabschedule_id_and_more`.
That migration **does not exist in any released django-celery-beat**.
Evidence:

- The lockfile pins `django-celery-beat==2.1.0` (the only release whose
  metadata permits the locked `Django==6.1.2`; every newer release caps
  `django<6.1`). The PyPI 2.1.0 wheel ships migrations 0001–0014 only.
- The file existed in `backend/.venv` but was **absent from the
  package's `RECORD`** — it was auto-generated locally by
  `manage.py makemigrations` on 2026-10-27 (file header) into
  site-packages, then referenced by `api.0012`.
- Why it was generated: the project sets
  `DEFAULT_AUTO_FIELD = BigAutoField`, while django-celery-beat 2.1.0's
  migrations create `AutoField` id columns and its `BeatConfig` does not
  override `default_auto_field`. Model state (BigAutoField) therefore
  diverged from migration state (AutoField), and `makemigrations`
  produced exactly this `AlterField` migration — verified by re-running
  `makemigrations --check --dry-run` with the stray file removed, which
  regenerated the identical migration name for `django_celery_beat`.

Consequence: any clean install (`uv sync` → stock 2.1.0) failed at
migration-graph build with `NodeNotFoundError`. The dev database only
worked because the stray file and its applied row existed locally.

### Resolution

1. `api.0012` dependency retargeted from the nonexistent
   `0015_alter_clockedschedule_id_alter_crontabschedule_id_and_more` to
   `0014_remove_clockedschedule_enabled` — the true leaf of the shipped
   migration history. The migration's operations are unchanged; the
   dependency edge is not persisted in any database, and `0014` is an
   ancestor of the old (stray) node, so every database that applied
   `api.0012` already has `0014` applied. No existing installation
   becomes inconsistent.
2. New `config.apps.DjangoCeleryBeatConfig` (referenced from
   `INSTALLED_APPS` in place of the bare `"django_celery_beat"` entry)
   pins `default_auto_field = "django.db.models.AutoField"` for the
   beat app only. This makes beat model state identical to its shipped
   migration state, so `makemigrations --check` is clean on a stock
   install and no stray migration is ever regenerated. Beat scheduler
   tables are tiny; integer primary keys are sufficient.
3. `pyproject.toml` constraint tightened to `django-celery-beat>=2.1.0,<2.2`
   so a future `uv lock --upgrade` cannot silently pull a release that
   requires `Django<6.1` (all 2.2+ releases do). `uv.lock` regenerated;
   resolved version unchanged (2.1.0).

### Alternatives Considered and Rejected

- **Depend on `0014` only, leave auto-field mismatch:** rejected —
  `makemigrations --check` then reports pending changes for
  `django_celery_beat` on every clean environment (verified), i.e. the
  phantom migration returns.
- **Vendor/patch the missing migration into site-packages or a fork:**
  rejected — unrepeatable from the lockfile, violates reproducibility,
  and adds unmaintained surface.
- **`MIGRATION_MODULES` override copying beat history:** rejected —
  would duplicate the entire third-party migration chain in-repo and
  drift on upgrades.
- **Upgrade django-celery-beat:** rejected — no release supports the
  locked Django 6.1.2 (`>=2.9` requires `django<6.1`; 2.2+ likewise).
- **Downgrade Django:** rejected — unrelated dependency change,
  forbidden by phase boundaries.

### Existing-Database Compatibility

- Databases that applied `api.0012` under the old graph: the dependency
  edge change is invisible to `django_migrations` (only app+name rows
  are stored); `0014` precedes the stray node everywhere, so the graph
  remains valid. Verified on `matchhire_mig43` (PostgreSQL) by
  recording the stray beat migration as applied and re-running
  `migrate` → "No migrations to apply".
- Databases whose beat tables already have `BigAutoField` columns
  (e.g. the dev DB, where the stray `0015` ran): Django does not
  validate column types at runtime; `AutoField` model state vs bigint
  columns is harmless for these small scheduler tables.
- The stray migration **file** must not exist in an environment (it is
  inside `.venv`, not the repo). It was removed from
  `backend/.venv`; recreate the venv (`uv sync`) if it reappears.

### Verification

- Fresh PostgreSQL database `matchhire_mig43`: full `migrate` applies
  all migrations including `api.0012`; `match_corpus_state` and
  `match_candidate_work` tables exist; the
  `match-work-drain-reconciliation` PeriodicTask exists exactly once on
  a 300-second IntervalSchedule; second `migrate` is a no-op;
  `makemigrations --check --dry-run` reports "No changes detected".
- `uv lock --check` and `uv sync --frozen --dry-run`: clean.
