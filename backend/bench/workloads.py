"""Deterministic synthetic workload generation for benchmarks.

All randomness flows through ``random.Random(seed)`` — identical seeds
produce identical workloads on every machine and run. Generation is
always performed OUTSIDE timed sections; benchmarks receive the same
pre-built input objects every iteration.

Skill and keyword terms are drawn from the real fixed vocabularies
(``skills_dictionary.json`` canonical names, domain-keyword canonicals)
so alias resolution and vocabulary filtering behave exactly as in
production. ``overlap_fraction`` controls how many of a job's skills
are drawn from the candidate pool, producing realistic partial overlap
instead of uniform-random disjoint sets.
"""

import json
import random
from dataclasses import dataclass, field
from functools import lru_cache

from api.extraction.domain_keywords import get_all_domain_keywords
from api.extraction.skill_extractor import DICTIONARY_PATH, get_skills_dictionary
from api.matching import CandidateInput, JobInput


@dataclass(frozen=True)
class WorkloadSpec:
    """Parameters for one synthetic workload."""

    name: str
    seed: int
    n_jobs: int
    n_candidates: int = 1
    candidate_skill_range: tuple[int, int] = (3, 8)
    job_skill_range: tuple[int, int] = (3, 10)
    candidate_kw_range: tuple[int, int] = (0, 4)
    job_kw_range: tuple[int, int] = (0, 4)
    # Fraction of each job's skills drawn from the union of candidate
    # skill sets (the rest from the full vocabulary) -> controlled overlap.
    overlap_fraction: float = 0.3
    # Candidate experience: "freshers" (0-2y or unknown), "mixed"
    # (None or 0-15y), "known" (always 0-15y).
    candidate_experience: str = "mixed"
    # Job experience: "mixed" covers no-requirement, min-only, ranges,
    # and max-only; "none" means every job has no requirement.
    job_experience: str = "mixed"
    # Probability that a generated job has EMPTY skills (tests the
    # both-empty / sparse paths).
    empty_job_skills_prob: float = 0.0
    empty_job_kw_prob: float = 0.0
    # "canonical" uses canonical skill names; "alias" rewrites ~half of
    # each skill set to dictionary aliases, exercising alias resolution
    # inside the timed matcher path.
    input_form: str = "canonical"


@dataclass(frozen=True)
class GeneratedWorkload:
    """Pre-built benchmark inputs — safe to reuse across iterations."""

    spec: WorkloadSpec
    candidates: tuple[CandidateInput, ...]
    # (job_id, JobInput) pairs; ids are 1..n_jobs, deterministic.
    jobs: tuple[tuple[int, JobInput], ...]
    meta: dict = field(default_factory=dict)

    @property
    def comparisons_per_candidate(self) -> int:
        return len(self.jobs)

    @property
    def total_comparisons(self) -> int:
        return len(self.candidates) * len(self.jobs)


@lru_cache(maxsize=1)
def skill_pool() -> tuple[str, ...]:
    """All canonical skill names from the fixed vocabulary."""
    return tuple(get_skills_dictionary().get_all_canonical_names())


@lru_cache(maxsize=1)
def keyword_pool() -> tuple[str, ...]:
    """All canonical domain keywords."""
    return tuple(get_all_domain_keywords())


@lru_cache(maxsize=1)
def alias_map() -> dict[str, tuple[str, ...]]:
    """canonical skill name -> its non-self aliases (deterministic order)."""
    with DICTIONARY_PATH.open(encoding="utf-8") as fh:
        data = json.load(fh)
    result: dict[str, tuple[str, ...]] = {}
    for entries in data["skills"].values():
        for entry in entries:
            canonical = entry["canonical"]
            aliases = tuple(
                a for a in entry.get("aliases", []) if a != canonical.lower()
            )
            result[canonical] = aliases
    return result


def _maybe_aliasify(
    rng: random.Random, names: tuple[str, ...], form: str
) -> tuple[str, ...]:
    """Rewrite ~half the terms to alias form when ``form == "alias"``."""
    if form != "alias":
        return names
    aliases = alias_map()
    out = []
    for name in names:
        choices = aliases.get(name, ())
        out.append(rng.choice(choices) if choices and rng.random() < 0.5 else name)
    return tuple(out)


def _rand_subset(
    rng: random.Random,
    pool: tuple[str, ...],
    size_range: tuple[int, int],
    overlap_pool: tuple[str, ...] = (),
    overlap_fraction: float = 0.0,
) -> tuple[str, ...]:
    """Draw a skill/keyword set, optionally biased toward overlap_pool."""
    lo, hi = size_range
    size = rng.randint(lo, hi)
    chosen: list[str] = []
    seen: set[str] = set()
    n_overlap = int(round(size * overlap_fraction)) if overlap_pool else 0
    for _ in range(n_overlap):
        term = rng.choice(overlap_pool)
        if term not in seen:
            seen.add(term)
            chosen.append(term)
    while len(chosen) < size:
        term = rng.choice(pool)
        if term not in seen:
            seen.add(term)
            chosen.append(term)
    return tuple(chosen)


def _candidate_experience(rng: random.Random, mode: str) -> float | None:
    if mode == "known":
        return round(rng.uniform(0.0, 15.0), 1)
    if mode == "freshers":
        return rng.choice([None, round(rng.uniform(0.0, 2.0), 1)])
    # mixed
    return rng.choice([None, round(rng.uniform(0.0, 15.0), 1)])


def _job_experience(rng: random.Random, mode: str) -> tuple[float | None, float | None]:
    if mode == "none":
        return None, None
    # mixed: cover no-requirement, min-only, min+max ranges, max-only,
    # and zero-minimum ("0-2 years" style) requirements.
    kind = rng.choice(["none", "min", "range", "max_only", "zero_min"])
    if kind == "none":
        return None, None
    if kind == "min":
        return round(rng.uniform(0.5, 8.0), 1), None
    if kind == "range":
        lo = round(rng.uniform(0.5, 6.0), 1)
        return lo, round(lo + rng.uniform(0.5, 6.0), 1)
    if kind == "max_only":
        return None, round(rng.uniform(1.0, 8.0), 1)
    return 0.0, round(rng.uniform(0.5, 4.0), 1)


def generate_workload(spec: WorkloadSpec) -> GeneratedWorkload:
    """Build the full workload deterministically from ``spec.seed``."""
    rng = random.Random(spec.seed)
    skills = skill_pool()
    keywords = keyword_pool()

    candidates: list[CandidateInput] = []
    for _ in range(spec.n_candidates):
        c_skills = _rand_subset(
            rng, skills, spec.candidate_skill_range, overlap_fraction=0.0
        )
        c_kws = _rand_subset(rng, keywords, spec.candidate_kw_range)
        candidates.append(
            CandidateInput.from_iterables(
                skills=_maybe_aliasify(rng, c_skills, spec.input_form),
                domain_keywords=c_kws,
                total_experience_years=_candidate_experience(
                    rng, spec.candidate_experience
                ),
            )
        )

    # Union of candidate skills drives controlled candidate/job overlap.
    candidate_skill_union = tuple(
        dict.fromkeys(s for c in candidates for s in c.skills)
    )

    jobs: list[tuple[int, JobInput]] = []
    for job_id in range(1, spec.n_jobs + 1):
        if rng.random() < spec.empty_job_skills_prob:
            j_skills: tuple[str, ...] = ()
        else:
            j_skills = _rand_subset(
                rng,
                skills,
                spec.job_skill_range,
                overlap_pool=candidate_skill_union,
                overlap_fraction=spec.overlap_fraction,
            )
        if rng.random() < spec.empty_job_kw_prob:
            j_kws: tuple[str, ...] = ()
        else:
            j_kws = _rand_subset(rng, keywords, spec.job_kw_range)
        exp_min, exp_max = _job_experience(rng, spec.job_experience)
        jobs.append(
            (
                job_id,
                JobInput.from_iterables(
                    skills=_maybe_aliasify(rng, j_skills, spec.input_form),
                    domain_keywords=j_kws,
                    experience_min_years=exp_min,
                    experience_max_years=exp_max,
                ),
            )
        )

    return GeneratedWorkload(
        spec=spec,
        candidates=tuple(candidates),
        jobs=tuple(jobs),
        meta={
            "seed": spec.seed,
            "skill_pool_size": len(skills),
            "keyword_pool_size": len(keywords),
        },
    )


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------

# Fixed seeds: changing a seed changes the workload, so seeds are part of
# the benchmark identity and recorded in every result.
SEED_BASE = 20261202


def size_spec(name: str, n_jobs: int, **overrides) -> WorkloadSpec:
    """Standard single-candidate workload at a given job-corpus size."""
    overrides.setdefault("seed", SEED_BASE)
    return WorkloadSpec(name=name, n_jobs=n_jobs, **overrides)


BATCH_SIZE_PRESETS: dict[str, WorkloadSpec] = {
    "small": size_spec("small_10jobs", 10),
    "medium": size_spec("medium_100jobs", 100),
    "large": size_spec("large_1000jobs", 1000),
    "stress": size_spec("stress_5000jobs", 5000),
}

# Profile-variation presets at the medium size — isolate which input
# dimension drives matcher cost.
MATCHER_VARIANTS: dict[str, WorkloadSpec] = {
    "baseline": size_spec(
        "matcher_baseline",
        200,
        candidate_skill_range=(3, 8),
        job_skill_range=(3, 10),
        candidate_kw_range=(0, 4),
        job_kw_range=(0, 4),
    ),
    "tiny_skill_sets": size_spec(
        "matcher_tiny_skills",
        200,
        candidate_skill_range=(1, 2),
        job_skill_range=(1, 2),
        candidate_kw_range=(0, 1),
        job_kw_range=(0, 1),
    ),
    "large_skill_sets": size_spec(
        "matcher_large_skills",
        200,
        candidate_skill_range=(12, 20),
        job_skill_range=(12, 20),
        candidate_kw_range=(5, 10),
        job_kw_range=(5, 10),
    ),
    "sparse_overlap": size_spec(
        "matcher_sparse",
        200,
        overlap_fraction=0.0,
        candidate_skill_range=(3, 8),
        job_skill_range=(3, 10),
    ),
    "dense_overlap": size_spec(
        "matcher_dense",
        200,
        overlap_fraction=0.8,
        candidate_skill_range=(3, 8),
        job_skill_range=(3, 10),
    ),
    "empty_inputs": size_spec(
        "matcher_empty",
        200,
        empty_job_skills_prob=0.5,
        empty_job_kw_prob=0.5,
        candidate_skill_range=(0, 4),
        job_skill_range=(0, 6),
        candidate_kw_range=(0, 2),
        job_kw_range=(0, 2),
    ),
    "freshers_unknown_exp": size_spec(
        "matcher_freshers",
        200,
        candidate_experience="freshers",
        job_experience="mixed",
    ),
    "no_experience": size_spec(
        "matcher_no_exp",
        200,
        candidate_experience="known",
        job_experience="none",
    ),
    "alias_heavy": size_spec(
        "matcher_alias",
        200,
        input_form="alias",
    ),
}


def eval_workload() -> GeneratedWorkload:
    """The golden evaluation dataset converted to matcher inputs.

    Labels are loaded for reference only — the benchmark times scoring,
    never reads relevance labels. Dataset CSVs are not modified.
    """
    from pathlib import Path

    from eval.dataset import load_dataset
    from eval.runner import to_candidate_input, to_job_input

    dataset = load_dataset(Path(__file__).resolve().parent.parent / "eval")
    candidates = tuple(to_candidate_input(c) for c in dataset.candidates)
    jobs = tuple((idx + 1, to_job_input(j)) for idx, j in enumerate(dataset.jobs))
    return GeneratedWorkload(
        spec=WorkloadSpec(
            name="golden_eval",
            seed=-1,
            n_jobs=len(jobs),
            n_candidates=len(candidates),
        ),
        candidates=candidates,
        jobs=jobs,
        meta={
            "source": "backend/eval CSVs (unmodified)",
            "candidates": len(candidates),
            "jobs": len(jobs),
        },
    )
