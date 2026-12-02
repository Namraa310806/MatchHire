# Performance Notes — Phase 4 Gate 6: Matching & Batch Benchmarks

Honest performance baseline for the v0 matching engine, the in-memory
batch scorer, the Django/ORM persistence path, and the Gate-5 cache
layer. This is a **measurement gate**: no matching formula, ranking,
persistence, caching, or architecture was changed to improve numbers.

- **Date:** 2026-12-02
- **Code under test:** `main` @ `384a5ed` (Gate 5 commit), plus the new
  `backend/bench/` harness (benchmarks only — no production code touched)
- **Matcher:** unmodified Gate-1 v0 engine
  (`0.50·skill + 0.30·experience + 0.20·keyword`, corpus-fitted
  `TfidfVectorizer` — never `UNIFORM_VECTORIZER` in scored paths)

## 1. Purpose and scope

Each layer is measured **separately**; there is no single headline
number. Layers:

| Suite | What is timed | Infrastructure |
|---|---|---|
| `matcher` | `match()` + components, `TfidfVectorizer.fit/transform` | pure Python, no I/O |
| `batch` | `score_batch` (score + rank sort), vectorizer fit, candidate scaling, empty inputs | pure Python, no I/O |
| `eval` | `eval.runner.evaluate` on the golden dataset | pure Python, no I/O |
| `db` | `score_candidate_for_jobs`, `compute_and_persist_matches` | PostgreSQL 15 (Docker) |
| `cache` | `cache_service` hits/misses/store/invalidate + DB fallbacks | Redis 7 (Docker) + PostgreSQL |

Deliberately excluded: HTTP/API layer (no read endpoint exists yet),
Celery worker overhead, ingestion, resume/GitHub pipelines, frontend.

## 2. Benchmark architecture

`backend/bench/` (new, benchmarks-only package):

- `workloads.py` — deterministic synthetic workloads. All randomness via
  `random.Random(seed)`; skill/keyword terms drawn from the **real**
  vocabularies (587 canonical skills, 233 domain keywords). Skills and
  keywords are canonical names unless `input_form="alias"`.
- `stats.py` — nearest-rank percentiles; **p95 reported only for n≥20,
  p99 only for n≥100** (otherwise `null`).
- `runner.py` — warmup iterations (untimed) then N timed iterations via
  `time.perf_counter()`; optional tracemalloc peak.
- `matcher.py`, `batch.py`, `db.py`, `cache.py`, `djfixtures.py`,
  `run.py` — suites and CLI.

Workload generation and vectorizer fitting happen **before** timed
sections (except the dedicated `vectorizer_fit` benchmarks, where fit
*is* the subject). Identical pre-built inputs are reused every
iteration.

## 3. Reproduce

```bash
cd backend
# pure-Python suites (no services needed)
uv run python -m bench.run --suite matcher,batch,eval \
    --json bench_results/run.json

# DB + cache suites need the compose services and a scratch database
# (matchhire_bench was created fresh + migrated for this gate):
docker compose up -d postgres redis
DB_NAME=matchhire_bench uv run python -m bench.run --suite db,cache \
    --json bench_results/run_db_cache.json
```

- Fixed seed: `SEED_BASE = 20261202` (per-spec seeds recorded in each
  result's `config.seed`; golden eval uses `seed=-1`, dataset-fixed).
- Iterations/warmups are hardcoded per benchmark (documented in source);
  they were chosen so wall-clock stays reasonable — see §9 caveats.
- JSON report contains `meta.environment` (OS/CPU/RAM/Python/package
  versions, DB engine+version, cache backend+location) and per-benchmark
  latency/throughput/work-unit.
- Raw JSON is machine-specific → `backend/bench/results/` is
  git-ignored; committed numbers live in this document only.

## 4. Environment (measured on this machine)

| Item | Value |
|---|---|
| OS | Windows 11 (10.0.26300), x86-64 |
| CPU | Intel64 Family 6 Model 186 Stepping 3 ( GenuineIntel ) |
| RAM | 16.8 GB |
| Python | 3.12.13 |
| Django | 6.1.2 · numpy 2.5.5 · redis-py 8.1.0 · psycopg2-binary 2.9.13 |
| PostgreSQL | 15.19 (Debian container, `postgres:15`, localhost:5432, db `matchhire_bench`) |
| Redis | `redis:7` container, localhost:6379 db 1 via `RedisCache` |
| scikit-learn | **not installed** — matcher is pure Python by design |

DB/cache benchmarks ran against the Docker services above — **real
PostgreSQL and real Redis**, not SQLite/LocMem substitutes.

## 5. Results

All latencies in **ms**; `n` = measured iterations (warmup excluded).
`p99` shown only where n≥100; `p95` only where n≥20.
Throughput units are explicit per row.

### 5.1 Pure matcher (Suite A)

`match_all_pairs` = one `match()` per candidate/job pair over the whole
variant corpus (200 pairs; no sort/persistence). `match_single` = one
`match()` call, 300 iterations.

| Benchmark | n | p50 | p95 | p99 | mean | throughput |
|---|---|---|---|---|---|---|
| match_all_pairs.baseline | 25 | 4.92 | 5.71 | — | 5.09 | 39,260 comparisons/s |
| match_all_pairs.tiny_skill_sets | 25 | 3.26 | 3.83 | — | 3.32 | 60,335 comparisons/s |
| match_all_pairs.large_skill_sets | 25 | 9.68 | 11.54 | — | 9.97 | 20,064 comparisons/s |
| match_all_pairs.sparse_overlap | 25 | 5.05 | 5.96 | — | 5.19 | 38,514 comparisons/s |
| match_all_pairs.dense_overlap | 25 | 4.93 | 5.64 | — | 5.03 | 39,738 comparisons/s |
| match_all_pairs.empty_inputs | 25 | 2.48 | 3.40 | — | 2.64 | 75,844 comparisons/s |
| match_all_pairs.freshers_unknown_exp | 25 | 4.81 | 6.95 | — | 5.13 | 39,006 comparisons/s |
| match_all_pairs.no_experience | 25 | 4.88 | 5.36 | — | 4.97 | 40,214 comparisons/s |
| match_all_pairs.alias_heavy | 25 | 5.81 | 8.48 | — | 6.07 | 32,930 comparisons/s |
| match_single.baseline | 300 | 0.007 | 0.008 | 0.015 | 0.008 | 129,556 calls/s |
| match_single.large_skill_sets | 300 | 0.019 | 0.053 | 0.098 | 0.025 | 39,498 calls/s |
| match_single.alias_heavy | 300 | 0.007 | 0.007 | 0.010 | 0.007 | 145,173 calls/s |

Component micro-benchmarks (baseline pair, n=500):

| Component | p50 | p99 | throughput |
|---|---|---|---|
| `skill_similarity` (2 transforms + cosine) | 0.004 | 0.028 | 175,488 calls/s |
| `keyword_overlap` (2 normalizations + Jaccard) | 0.001 | 0.002 | 801,283 calls/s |
| `experience_match` | 0.001 | 0.001 | 1,743,976 calls/s |
| `transform()` × 2 (one pair) | 0.003 | 0.007 | 321,772 pairs/s |

Vectorizer fit cost (documents = jobs):

| Corpus | n | p50 | mean | throughput |
|---|---|---|---|---|
| 10 docs | 50 | 0.013 | 0.013 | 745,712 docs/s |
| 100 docs | 30 | 0.141 | 0.157 | 638,665 docs/s |
| 1,000 docs | 10 | 1.688 | 2.070 | 483,057 docs/s |
| 5,000 docs | 3 | 8.459 | 8.540 | 585,466 docs/s |

Observations (measured, not extrapolated):
- Skill-set size is the dominant input dimension: large sets ~2× the
  per-comparison cost of baseline, ~3× tiny.
- Alias-form inputs cost ~15–20% more per comparison (extra
  `resolve_alias` work per term).
- Empty/sparse inputs are cheapest per comparison but still pay fixed
  per-call overhead (~12µs floor at n=300 single calls).
- `fit` scales roughly linearly (~1.7 ms per 1,000 docs here) and is
  **<5% of a 1,000-job scoring pass** — fitting is not the bottleneck.

### 5.2 In-memory batch scoring (Suite B)

| Benchmark | n | p50 | p95 | p99 | mean | throughput |
|---|---|---|---|---|---|---|
| score_batch.small (10 jobs) | 200 | 0.078 | 0.103 | 0.221 | 0.088 | 114,264 jobs/s |
| score_batch.medium (100) | 100 | 0.870 | 1.678 | 2.167 | 0.982 | 101,786 jobs/s |
| score_batch.large (1,000) | 30 | 38.77 | 60.39 | — | 41.86 | 23,887 jobs/s |
| score_batch.stress (5,000) | 8 | 201.69 | — | — | 207.19 | 24,133 jobs/s |
| score_batch.empty_inputs (200) | 100 | 0.512 | 0.702 | 0.956 | 0.542 | 368,752 jobs/s |
| vectorizer_fit (10/100/1000/5000) | — | see §5.1 | | | | |

Candidate-count scaling (comparisons = candidates × jobs):

| Benchmark | n | p50 | mean | throughput |
|---|---|---|---|---|
| cand5 × 100 jobs | 15 | 16.62 | 17.08 | 29,268 comparisons/s |
| cand5 × 1,000 jobs | 5 | 186.31 | 188.24 | 26,562 comparisons/s |
| cand1 × 1,000 dense | 5 | 61.55 | 61.60 | 16,233 comparisons/s |
| cand1 × 1,000 sparse/empty-heavy | 5 | 27.30 | 27.36 | 36,547 comparisons/s |

Golden-eval reference workload:

| Benchmark | n | p50 | p95 | mean | throughput |
|---|---|---|---|---|---|
| eval.full_evaluate (10 cand × 60 jobs = 600 pairs + metrics) | 20 | 6.46 | 9.33 | 7.02 | 85,494 comparisons/s |

Memory (tracemalloc peak *simultaneously-live traced bytes* during
measured iterations — see §9 caveat): score_batch.large ≈ 355 KB,
stress ≈ 1.77 MB, cand5×1000 ≈ 353 KB.

### 5.3 Database-backed scoring (Suite C) — PostgreSQL 15

`score_candidate_for_jobs` = ORM load + vectorizer fit + batch score,
no writes/locks. `compute_and_persist_matches` = full Gate-4 run
(profile+job `select_for_update`, fingerprints, scoring, bulk upsert,
stale-row delete, epoch advance, post-commit Redis population).
Measured iterations UPDATE existing MatchScore rows (warmup did INSERTs).

| Benchmark | jobs | queries/run | n | p50 | mean | throughput |
|---|---|---|---|---|---|---|
| score_candidate_for_jobs.small | 10 | 22 | 30 | 39.3 | 39.0 | 257 jobs/s |
| compute_and_persist_matches.small | 10 | 52 | 10 | 109.7 | 113.5 | 88 jobs/s |
| score_candidate_for_jobs.medium | 100 | 202 | 20 | 318.3 | 331.9 | 301 jobs/s |
| compute_and_persist_matches.medium | 100 | 412 | 8 | 794.9 | 806.5 | 124 jobs/s |
| score_candidate_for_jobs.large | 1,000 | 2,002 | 8 | 3,593 | 3,626 | 276 jobs/s |
| compute_and_persist_matches.large | 1,000 | 4,012 | 4 | 8,047 | 8,209 | 122 jobs/s |
| score_candidate_for_jobs.stress | 5,000 | 10,002 | 3 | 17,406 | 17,311 | 289 jobs/s |
| compute_and_persist_matches.stress | 5,000 | 20,012 | 2 | 38,940 | 38,974 | 128 jobs/s |

Query counts are exact (Django query-log limit raised to 10⁹ for the
probes). Structure: ~2 queries/job for score-only, ~4/job for persist —
consistent with per-job `JobSkill`/`job_input_for`/fingerprint reads
(N+1 pattern, **measured, not fixed** — see §13).

Run-to-run variance note: an earlier identical DB run measured ~40%
lower latencies (e.g. stress persist p50 ≈ 24.1 s vs 38.9 s here).
Treat DB numbers as order-of-magnitude on this machine, not stable SLAs.

### 5.4 Cache behavior (Suite D) — real Redis 7

Fixture: 1,000 jobs scored once (untimed) so caches were populated via
the real post-commit path. Hit benchmarks ran before any invalidation.

| Benchmark | n | p50 | p95 | p99 | mean | throughput |
|---|---|---|---|---|---|---|
| match_score_hit (payload + 3 gen reads) | 200 | 2.50 | 7.69 | 13.44 | 3.32 | 301 reads/s |
| top50_hit | 200 | 0.46 | 0.87 | 1.08 | 0.51 | 1,958 reads/s |
| match_score_miss_absent | 200 | 0.38 | 0.65 | 0.83 | 0.41 | 2,419 reads/s |
| top50_cold_miss (key deleted) | 200 | 0.32 | 0.77 | 1.15 | 0.39 | 2,554 reads/s |
| db_fallback_single (`match_score_for`) | 200 | 2.28 | 3.06 | 3.56 | 2.23 | 448 queries/s |
| db_fallback_top50 (`top_match_scores`) | 200 | 4.30 | 8.18 | 10.06 | 4.54 | 220 queries/s |
| store_match_results (1,001 payload writes) | 10 | 939.0 | — | — | 933.4 | 1,072 writes/s |
| invalidate_candidate_matches | 200 | 2.68 | 5.45 | 6.26 | 3.07 | 326/s |
| invalidate_job_caches | 200 | 4.77 | 13.59 | 20.44 | 5.81 | 172/s |
| advance_score_epoch | 200 | 1.94 | 3.97 | 5.01 | 2.24 | 446/s |

Notes: `match_score_hit` costs ~6× a top50 hit because each read
validates 3 generation counters (extra Redis GETs) plus payload
deserialization; misses are cheaper than hits (an absent payload
returns before generation validation runs). `store_match_results`
for 1,000 scores ≈ 0.94 s — it is ~12% of a 1,000-job
`compute_and_persist_matches` run.

## 6. Profiling (cProfile, score_batch × 1,000 jobs × 20 iters = 1.55 s)

Top cumulative costs inside the pure matcher path:

| Function | cumtime share | What it does |
|---|---|---|
| `tfidf.transform` (40k calls) | ~48% | per-term `term_weight` + `normalize_skill_names` |
| `normalize_skill_names` | ~31% of total | `resolve_alias` dict lookup + strip per term (209k `term_weight`, 209k `resolve_alias` calls) |
| `cosine_similarity` | ~17% | dot product + norms over sparse dicts |
| `keyword_overlap` path | ~14% | `normalize_domain_keywords` per call |
| `MatchResult.__post_init__` | ~7% | per-result validation |

**Candidate bottlenecks for a future gate (evidence only, NOT fixed):**
1. **N+1 ORM reads** — ~2–4 queries/job in the DB path (20k queries at
   5k jobs). Largest measured DB cost by far.
2. **Repeated normalization** — candidate skills/keywords are
   re-normalized for every job (transform called 2× per pair; candidate
   side is identical across the batch). Precomputing candidate vectors
   once per batch is the obvious algorithmic win.
3. Per-term Python overhead in `normalize_skill_names`/`resolve_alias`
   (~30% of matcher time) — vectorization or caching could help, but
   changes semantics surface area; deferred.

## 7. Correctness verification (all after benchmark code was written)

| Command | Result |
|---|---|
| `uv run pytest api/tests/test_matching api/tests/test_eval api/tests/test_gate4 api/tests/test_gate5 api/tests/test_bench -q` | **274 passed** in 33.81s |
| `uv run pytest api/ -q` | **885 passed, 3 skipped**, 16 pre-existing RuntimeWarnings (model re-registration in `test_seed_dev_data.py`, unrelated) in 143.76s |
| `uv run ruff check api/ bench/` | All checks passed |
| `uv run mypy api/ bench/` | no issues (2 bench errors found & fixed) |
| `uv run python manage.py check` | no issues (0 silenced) |
| `DB_NAME=matchhire_bench uv run python manage.py makemigrations --check --dry-run` | No changes detected |
| `git diff --check` | clean |

Benchmark-path integrity: harness calls the **unmodified**
`match()`/`score_batch()`/`compute_and_persist_matches()`/
`cache_service` functions; no scoring formula, validation, or test was
weakened; golden labels untouched (`eval.full_evaluate` reads labels
for metrics only, as the eval runner always has).

## 8. What was established / not established

**Established (measured here):**
- Pure matcher ≈ 20k–76k comparisons/s depending on input profile;
  ~40µs/comparison at 1,000-job corpus scale, ~7µs at small scale.
- In-memory 5,000-job batch ≈ 0.2 s; vectorizer fit ≈ 9 ms — scoring,
  not fitting, dominates.
- DB path is ~100–300× slower per job than pure scoring, driven by
  ~2–4 queries/job (N+1 reads) plus lock/fingerprint/persist work.
- Cache hits are sub-ms-to-few-ms; DB fallbacks are single-digit ms;
  cache population ~0.9 s per 1,000 scores.

**NOT established:**
- Production traffic patterns (synthetic workloads only).
- Multi-worker/concurrent behavior (single-process benchmarks).
- p99/p95 for DB and large-batch suites (insufficient samples — gated
  by design, reported as `n/a`).
- Any claim about <X ms SLAs — local Docker Postgres/Redis on a laptop.

## 9. Limitations & caveats

- **Synthetic data**: vocab terms are real, distributions are not
  production-like; overlap is parameterized, not learned.
- **Iteration counts** are small for expensive workloads (stress DB
  persist n=2) — reported honestly; percentiles gated by sample count.
- **tracemalloc "peak"** reports simultaneously-live traced bytes, not
  total allocations — useful only as a rough scale indicator.
- **DB variance**: two identical DB runs differed ~40% (container/host
  contention); treat as order-of-magnitude.
- **Cache suite** ran against dev Redis db 1 on the same Docker host —
  localhost RTT ≈ sub-ms; remote Redis would differ.
- **Fixture realism**: jobs have minimal text fields; `domain_keywords`
  and skills come from the same generator as the pure suites.
- **eligible_jobs()** sees only benchmark jobs because a dedicated
  `matchhire_bench` database was used; on a shared dev DB the eligible
  set would include all active jobs.
- Stress 5,000 was practical (ran fully); no workload was omitted.

## 10. Candidate bottlenecks for a future optimization gate

Ranked by measured evidence (do NOT implement here):

1. **N+1 ORM reads in `job_input_for`/fingerprint paths** — ~2–4
   queries/job ⇒ ~20k queries per 5k-job run; dominates DB latency.
   Fix direction: `prefetch_related`/`in_bulk` for JobSkill→Skill.
2. **Per-pair candidate re-normalization** — candidate transform is
   loop-invariant across a batch; ~30–48% of pure-matcher time is
   transform/normalize. Fix direction: hoist candidate vectorization
   (requires care to preserve exact `match()` semantics).
3. **Post-commit cache population is synchronous** (~0.9 s/1k scores)
   inside `compute_and_persist_matches`'s caller-visible duration —
   candidate for async offload if it ever matters (it is outside the DB
   transaction already).
