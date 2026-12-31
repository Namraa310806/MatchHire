import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchJobs } from "../api/endpoints";
import type { JobFilters } from "../api/types";
import { ApiError } from "../api/client";
import JobCard from "../components/JobCard";
import Pagination from "../components/Pagination";
import { EmptyState, ErrorState, LoadingSkeleton } from "../components/States";

const PAGE_SIZE = 20;
const EMPTY_FILTERS: JobFilters = {};

export default function JobsPage() {
  const [draft, setDraft] = useState<JobFilters>({});
  const [applied, setApplied] = useState<JobFilters>({});
  const [page, setPage] = useState(1);

  const query = useQuery({
    queryKey: ["jobs", page, applied],
    queryFn: () => fetchJobs(page, PAGE_SIZE, applied),
  });

  const set = (key: keyof JobFilters) => (value: string) => {
    const next = { ...draft, [key]: value || undefined };
    setDraft(next);
    // Enum filters apply immediately; text filters wait for submit.
    if (key === "remote_type" || key === "role_type") {
      setApplied(next);
      setPage(1);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    setApplied(draft);
    setPage(1);
  };

  const resetFilters = () => {
    setDraft(EMPTY_FILTERS);
    setApplied(EMPTY_FILTERS);
    setPage(1);
  };

  const hasFilters = Object.values(applied).some(Boolean);
  const data = query.data;

  return (
    <div className="page">
      <div className="page-header">
        <h1>Find jobs</h1>
        <p className="page-subtitle">
          Browse openings ingested from official company sources.
        </p>
      </div>

      <form className="filter-bar" onSubmit={handleSubmit} aria-label="Job filters">
        <div className="field field-search">
          <label htmlFor="q" className="sr-only">
            Search jobs
          </label>
          <input
            id="q"
            type="search"
            placeholder="Search title or description"
            value={draft.q ?? ""}
            onChange={(e) => set("q")(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="company">Company</label>
          <input
            id="company"
            type="text"
            value={draft.company ?? ""}
            onChange={(e) => set("company")(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="location">Location</label>
          <input
            id="location"
            type="text"
            value={draft.location ?? ""}
            onChange={(e) => set("location")(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="remote_type">Work mode</label>
          <select
            id="remote_type"
            value={draft.remote_type ?? ""}
            onChange={(e) => set("remote_type")(e.target.value)}
          >
            <option value="">Any</option>
            <option value="on-site">On-site</option>
            <option value="remote">Remote</option>
            <option value="hybrid">Hybrid</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="role_type">Job type</label>
          <select
            id="role_type"
            value={draft.role_type ?? ""}
            onChange={(e) => set("role_type")(e.target.value)}
          >
            <option value="">Any</option>
            <option value="full-time">Full-time</option>
            <option value="internship">Internship</option>
            <option value="contract">Contract</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="skills">Skills</label>
          <input
            id="skills"
            type="text"
            placeholder="e.g. Python, React"
            value={draft.skills ?? ""}
            onChange={(e) => set("skills")(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="min_experience_years">Min. experience (yrs)</label>
          <input
            id="min_experience_years"
            type="number"
            min="0"
            step="0.5"
            value={draft.min_experience_years ?? ""}
            onChange={(e) => set("min_experience_years")(e.target.value)}
          />
        </div>
        <div className="field field-salary">
          <label htmlFor="salary_min">Salary min</label>
          <input
            id="salary_min"
            type="number"
            min="0"
            value={draft.salary_min ?? ""}
            onChange={(e) => set("salary_min")(e.target.value)}
          />
        </div>
        <div className="field field-salary">
          <label htmlFor="salary_max">Salary max</label>
          <input
            id="salary_max"
            type="number"
            min="0"
            value={draft.salary_max ?? ""}
            onChange={(e) => set("salary_max")(e.target.value)}
          />
        </div>
        <div className="filter-actions">
          <button type="submit" className="btn btn-primary">
            Search
          </button>
          <button type="button" className="btn" onClick={resetFilters}>
            Reset
          </button>
        </div>
      </form>

      {query.isPending && <LoadingSkeleton />}
      {query.isError && (
        <ErrorState
          message={
            query.error instanceof ApiError
              ? query.error.detail
              : "Could not load jobs. Please try again."
          }
          onRetry={() => query.refetch()}
        />
      )}
      {data && (
        <>
          <p className="result-count" role="status">
            {data.count} job{data.count === 1 ? "" : "s"} found
          </p>
          {data.results.length === 0 ? (
            <EmptyState title="No jobs match your filters">
              <p>Try broadening your search or resetting the filters.</p>
              {hasFilters && (
                <button type="button" className="btn" onClick={resetFilters}>
                  Reset filters
                </button>
              )}
            </EmptyState>
          ) : (
            <ul className="job-list">
              {data.results.map((job) => (
                <JobCard key={job.id} job={job} to={`/jobs/${job.id}`} />
              ))}
            </ul>
          )}
          {(data.next || data.previous) && (
            <Pagination
              page={page}
              hasNext={data.next !== null}
              hasPrev={data.previous !== null}
              onPage={setPage}
              disabled={query.isFetching}
            />
          )}
        </>
      )}
    </div>
  );
}
