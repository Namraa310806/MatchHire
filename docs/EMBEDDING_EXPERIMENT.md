# Embedding Matcher v1 — Phase 4 Gate 8 Experiment

Experimental evaluation of sentence-embedding skill similarity vs. the
production TF-IDF matcher. **This is an experiment gate, not a
migration.** The TF-IDF matcher remains the production/default matcher;
nothing in the default path changed.

- **Date:** 2026-12-12
- **Code:** `main` @ Gate-7 commit `04241e6` + this gate's changes (uncommitted at time of writing)
- **Model:** `sentence-transformers/all-MiniLM-L6-v2`, CPU, dim=384
- **Dataset:** `backend/eval/` golden set — 10 synthetic candidates ×
  60 synthetic jobs, rubric-generated labels (see Limitations)

## 1. Experiment objective

Playbook (`MatchHire_Prompt_Playbook.md` → "phase4: add embedding
matcher (v1) as an experiment"): test whether semantic embeddings
improve matching quality over pure-Python TF-IDF, measured — not
assumed — on the golden evaluation set, keeping v0 fully intact.

## 2. Architecture and model/provider choice

New isolated package `backend/api/matching/embeddings/`:

| Module | Role |
|---|---|
| `vectors.py` | Pure-Python dense-vector ops: `as_vector`, `l2_normalize`, `mean_pool`, `cosine_similarity`, `zero_vector`. No NumPy, no I/O. |
| `provider.py` | `EmbeddingProvider` protocol (`model_name`, `dimension`, `embed_texts`). |
| `sentence_transformers.py` | Lazy `SentenceTransformerProvider` wrapping all-MiniLM-L6-v2 on CPU. torch/transformers import and model construction happen only on first use. |
| `skills.py` | `SkillEmbeddingIndex`: canonicalizes via the SAME `normalize_skill_names` as TF-IDF (no duplicated alias logic), batch-embeds the union of canonical skill names, mean-pools + L2-normalizes per skill set, caches per frozenset. |
| `matcher.py` | `match_v1` / `score_batch_v1` / `embedding_skill_similarity` — identical 3-signal formula and `MatchResult` contract as `match()`; only the skill signal differs. |

**Provider decision (approved):** real sentence-transformers model —
playbook-specified, free/local, no paid API. Unit tests use a
deterministic hash-based fake provider; no test loads the model or
network.

**Storage decision (approved):** the playbook's "store job embeddings
at ingestion, versioned by model name" was descoped per gate
constraints — **no DB columns, no migrations, no ingestion/Celery
changes, no persisted vectors**. `SkillEmbeddingIndex.fit()` is the
in-memory analogue of ingestion-time precompute, rebuilt per scoring
run when the flag is enabled.

## 3. Input representation

Approved choice: **mean-pool per skill**. Each canonical skill name is
embedded individually; a skill set's vector is the L2-normalized
mean of its member embeddings. Canonicalization reuses
`normalize_skill_names` — aliases resolve identically to TF-IDF and
out-of-vocabulary terms are dropped identically. Empty-after-
normalization sets map to the zero vector.

## 4. Embedding and similarity formula

```
skill_sim_v1 = clamp(cosine(pool(candidate.skills), pool(job.skills)), 0, 1)
total_v1      = 0.50*skill_sim_v1 + 0.30*experience_match + 0.20*keyword_overlap
```

Same `MatchConfig` weights, same `experience_match`/`keyword_overlap`
functions, same [0,1] clamp and `MatchResult` validation as v0. Cosine
is computed over L2-normalized pooled vectors in pure Python.
Negative cosine is clamped to 0 (documented; embeddings can be
negative, v0's sparse cosine cannot).

**Calibration caveat:** v1 `total_score` values are NOT claimed
calibrated or comparable to v0 totals — only the ranking is evaluated.

## 5. Normalization and edge-case behavior

- Provider encodes with `normalize_embeddings=True`; pooled vectors
  are L2-normalized again after averaging.
- Zero vector (empty skill set) → cosine = 0.0 with anything.
- Dimension mismatch, non-finite elements, empty vectors → `ValueError`.
- Deterministic: fixed model weights, sorted canonical-name order,
  frozenset caching; `score_batch_v1` sorts by `(-total_score,
  job_id)` exactly like `score_batch`.

## 6. Dataset and evaluation methodology

- Same `backend/eval/` CSVs, same labels, same needs-review exclusion
  (`eval.runner.eligible_jobs_for` shared by both runners), same
  metric definitions (`eval.metrics`), same tie-break.
- `eval.embedding_runner.evaluate_embedding` mirrors `evaluate()`;
  `compare_results` diffs full ranked pools per candidate.
- Reproduce: `cd backend && uv run python -m eval.embedding_runner`
  (first run downloads ~90 MB of model weights to the HF cache).
- **Disclosure:** the dataset is synthetic and labels were generated
  by a documented rubric correlated with matcher signal families —
  not independent human annotation (see docs/EVAL.md limitations).

## 7. TF-IDF baseline results (unchanged, verified this run)

| Metric | v0 TF-IDF |
|---|---|
| Precision@5 | 0.9200 |
| Precision@10 | 0.8600 |
| nDCG@10 | 0.9498 |
| MRR | 1.0000 |

Identical to the Gate-2 recorded values — baseline reproduced.

## 8. Embedding results (all-MiniLM-L6-v2, mean-pool, cosine)

| Metric | v0 TF-IDF | v1 Embedding | Δ |
|---|---|---|---|
| Precision@5 | 0.9200 | 0.8600 | **−0.0600** |
| Precision@10 | 0.8600 | 0.8000 | **−0.0600** |
| nDCG@10 | 0.9498 | 0.9093 | **−0.0405** |
| MRR | 1.0000 | 1.0000 | 0.0000 |

Per-candidate (P@5 / P@10 / nDCG@10):

| Candidate | v0 P@5 | v1 P@5 | v0 P@10 | v1 P@10 | v0 nDCG | v1 nDCG | Verdict |
|---|---|---|---|---|---|---|---|
| c01_ml_fresher | 1.00 | 1.00 | 1.00 | 1.00 | 0.995 | 1.000 | improved |
| c02_frontend_react_fresher | 1.00 | 1.00 | 0.90 | 0.90 | 0.963 | 0.962 | regressed |
| c03_devops_engineer | 1.00 | 1.00 | 1.00 | 1.00 | 0.996 | 0.996 | tied |
| c04_vlsi_embedded | 1.00 | **0.60** | 0.60 | **0.30** | 1.000 | **0.784** | regressed |
| c05_java_backend_dev | 1.00 | 1.00 | 1.00 | 1.00 | 1.000 | 1.000 | tied |
| c06_data_analyst | 1.00 | 1.00 | 1.00 | 1.00 | 1.000 | 0.966 | regressed |
| c07_android_dev | 0.20 | 0.20 | 0.10 | 0.10 | 0.639 | 0.639 | tied |
| c08_security_analyst | 1.00 | 1.00 | 1.00 | 1.00 | 1.000 | 1.000 | tied |
| c09_qa_engineer | 1.00 | **0.80** | 1.00 | **0.70** | 1.000 | **0.842** | regressed |
| c10_fullstack_unknown | 1.00 | 1.00 | 1.00 | 1.00 | 0.905 | 0.905 | tied |

("tied" = sum of the four metric deltas ≈ 0; several tied candidates
still had large *irrelevant-tail* reshuffles — see §9.)

## 9. Per-candidate ranking differences and analysis

**c04_vlsi_embedded — the big regression (P@5 1.00→0.60).**
TF-IDF top-5: j48/j46/j50 (label 2) + j45/j47 (label 1). Embedding
top-5 keeps the three label-2 jobs but replaces j45 (VLSI Design,
Verilog/SystemVerilog/VHDL/FPGA) and j47 (FPGA Engineer) with label-0
jobs j51 (Security Analyst: SIEM/SOC/Wireshark/Nmap/Linux), j21
(FastAPI: Python/FastAPI/PostgreSQL/Docker), j25 (API Developer),
j42 (Analytics Engineer), j53 (SOC Analyst). Cause: c04's skill set is
software-heavy; mean-pooling dilutes the distinctive hardware terms
(Verilog/VHDL/FPGA), so the pooled vector sits closer to generic
Python/Linux jobs than to pure-hardware roles — while SIEM/SOC/Linux
skills are semantically near c04's OS/networking terms. This is BOTH
a genuine embedding weakness (mean-pooling dilutes rare discriminative
skills) AND partly label noise: j45/j47/j49 are label 1 partly due to
the experience floor, and jobs like j51 may be borderline-relevant in
reality that the rubric scored 0 (rubric uses canonical overlap, blind
to synonyms — the same blindness embeddings exploit).

**c09_qa_engineer (P@5 1.00→0.80, P@10 1.00→0.70).** j21 FastAPI
Developer (label 0, Python/PostgreSQL/Docker) jumped rank 19→4 —
semantic false positive: QA's Python/Pytest skills embed near
backend-Python skills. j56 (label 1) fell out of top-10.

**c02_frontend_react_fresher.** j36 Linux System Administrator
(label 0) entered top-10 at rank 8 (Linux/Bash/Nginx semantically near
frontend tooling skills); nDCG −0.001 — marginal.

**c01_ml_fresher — the one improvement.** nDCG 0.995→1.000 (perfect
ordering): Django/backend jobs j19/j20 moved ranks 11,12→8,9 and j07
moved 7→3. Plausibly the synonym/near-skill credit v0 lacks.

**c07_android_dev — instructive "tied".** Metrics identical, but the
ranking reshuffled massively: label-0 jobs j51/j55/j21/j25/j46 took
top spots (embedding semantic false positives — mobile-adjacent
skills) while j59 (the only relevant job) stayed #1. v0's flat 0.30
tail at least kept irrelevant order arbitrary-but-stable; v1 produces
confident-looking but wrong ordering of the irrelevant tail. Metrics
don't see this because only one job is relevant.

**Synonym cases v0 failed on:** partially confirmed — c01's backend
jobs rose (the predicted win), but the same mechanism produces
false positives elsewhere (c04, c09, c07).

## 10. Performance and memory observations

Measured on this machine (Windows 11, Python 3.12.13, torch 2.15.0+cpu,
`bench/results/gate8_bench_embeddings.json`; warmup excluded; model
weights already in HF cache — first-ever run adds a ~90 MB download):

| Benchmark | n | p50 | mean | throughput | peak traced mem |
|---|---|---|---|---|---|
| encode_skill_texts.corpus (587 unique skills, 1 call) | 10 | 1395 ms | 1410 ms | 416 texts/s | 7.4 MB |
| index_build.2k (fit + pool all job vectors) | 5 | 4814 ms | 4864 ms | 411 jobs/s | 33.1 MB |
| index_build.20k | 3 | 29368 ms | 29175 ms | 686 jobs/s | 264.6 MB |
| score_batch_v1.2k (precomputed index) | 10 | 620 ms | 637 ms | 3,142 jobs/s | 0.6 MB |
| score_batch_v1.20k | 6 | 5422 ms | 5505 ms | 3,633 jobs/s | 7.1 MB |
| cosine_pair (384-dim) | 500 | 0.04 ms | 0.05 ms | 20,534 calls/s | — |
| full_eval.golden (10×60 pairs + index fit) | 5 | 543 ms | 536 ms | 1,119 pairs/s | 2.2 MB |
| model_load (cold, cached weights) | 3 | 1510 ms | 1492 ms | — | — |

Process working set after model load + encode: **~508 MB RSS**
(tasklist measurement; baseline interpreter ~13 MB). torch+ST+deps add
**~745 MB** to site-packages (torch 517 MB, scipy 98 MB, transformers
67 MB, sklearn 32 MB, numpy 26 MB, sentence-transformers 5.7 MB —
numpy may overlap pre-existing deps).

Context vs v0 (docs/PERFORMANCE_NOTES.md, same machine):

- v0 `score_batch` ≈ 24k jobs/s at 5k jobs; v1 `score_batch_v1` ≈
  **3.6k jobs/s at 20k — ~7× slower scoring** even with precomputed
  vectors (dense 384-dim pure-Python cosine vs sparse dict).
- v0 full golden eval ≈ 6.5 ms; v1 ≈ **544 ms (~84×)** — dominated by
  per-run index rebuild.
- **Because nothing is persisted (approved decision), every scoring
  run under the flag pays `index_build`**: ~4.8 s at 2k jobs, ~29 s at
  20k jobs, before any candidate is scored. Amortization would
  require the ingestion-time storage the gate descoped.
- Model load ~1.5–2.4 s per process; workers would each pay it once.

## 11. Limitations and risks

1. Synthetic dataset + rubric labels correlated with matcher inputs —
   metrics are optimistic for BOTH matchers; "false positives" may
   partly be label noise (see c04 analysis).
2. Mean-pooling dilutes rare discriminative skills (c04) — a
   representational choice, not tested alternatives (e.g., max-pool,
   per-skill max similarity).
3. v1 ranking of irrelevant tails changed substantially while metrics
   stayed flat — metrics are insensitive to tail order; real feeds
   would show different (possibly worse) job ordering for weak matches.
4. No production-scale evidence: 20k-job benchmark is synthetic;
   persistence, Celery, cache paths untested under the flag.
5. torch adds ~0.5 GB RSS per worker + ~745 MB image deps; first model
  download needs network egress to HuggingFace.
6. Cosine-clamp-to-0 discards negative similarity signal arbitrarily.
7. Flag path (`MATCHER_SKILL_SIGNAL=embedding`) recomputes embeddings
   per scoring run — viable only for experiments/tiny corpora.
8. Matcher-configuration invalidation (post-gate audit): match-cache
   payloads and the within-run input fingerprint embed a matcher
   identity (`tfidf` or `embedding:<model>`), so flipping the flag or
   swapping the model turns cached top-50/individual results into
   misses. Persisted `MatchScore` rows carry no matcher identity —
   they refresh on each candidate's next `compute_matches` run, the
   same semantics as any scoring change. Operators enabling the flag
   should trigger recomputation (and may flush caches) to avoid
   serving pre-flip DB rows.

## 12. Recommendation

**Do not ship; retain TF-IDF as production default.** Measured result:
embeddings are worse on every aggregate metric (P@5 −0.06, P@10 −0.06,
nDCG@10 −0.04) at ~7× scoring cost plus ~0.5 GB/process memory and a
heavy dependency. The predicted synonym win materialized only for
c01 (+0.005 nDCG) and was outweighed by semantic false positives
(c04, c09) and mean-pooling dilution. The experiment infrastructure
(`api.matching.embeddings`, flag, eval/bench harness) is retained,
flag-default-disabled, for future re-evaluation if the input
representation (max-pool / per-skill similarity / hybrid TF-IDF+embedding
score) or a better dataset justifies it. Any future migration would
need: persisted versioned job embeddings, a re-tuned evaluation on
human-labeled data, and a new decision record.

Decision recorded in `docs/DECISIONS.md` (Gate 8 section) and
`docs/EVAL.md` (Gate-8 addendum).
