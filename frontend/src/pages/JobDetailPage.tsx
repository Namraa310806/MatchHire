import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchJobDetail } from "../api/endpoints";
import { ApiError } from "../api/client";
import ApplyButton from "../components/ApplyButton";
import { ErrorState, LoadingSkeleton } from "../components/States";
import {
  formatDate,
  formatExperience,
  formatRemote,
  formatRole,
  formatSalary,
} from "../utils/format";

export default function JobDetailPage() {
  const { id } = useParams<{ id: string }>();
  const jobId = Number(id);

  const query = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => fetchJobDetail(jobId),
    enabled: Number.isInteger(jobId) && jobId > 0,
    retry: false,
  });

  if (query.isPending) return <LoadingSkeleton lines={6} />;
  if (query.isError || !query.data) {
    return (
      <div className="page">
        <ErrorState
          message={
            query.error instanceof ApiError && query.error.status === 404
              ? "This job is no longer available."
              : "Could not load this job. Please try again."
          }
          onRetry={query.error instanceof ApiError && query.error.status === 404 ? undefined : () => query.refetch()}
        />
        <p>
          <Link to="/jobs">← Back to jobs</Link>
        </p>
      </div>
    );
  }

  const job = query.data;
  const salary = formatSalary(job.salary_min, job.salary_max, job.salary_currency);
  const experience = formatExperience(job.experience_min_years, job.experience_max_years);
  const posted = formatDate(job.posted_date);

  const facts: Array<[string, string | null]> = [
    ["Company", job.company],
    ["Location", job.location],
    ["Work mode", formatRemote(job.remote_type) || null],
    ["Job type", formatRole(job.role_type) || null],
    ["Experience", experience],
    ["Salary", salary],
    ["Posted", posted],
  ];

  return (
    <div className="page job-detail">
      <p>
        <Link to="/jobs">← Back to jobs</Link>
      </p>
      <div className="page-header">
        <h1>{job.title}</h1>
        <p className="page-subtitle">
          {job.company}
          {job.is_sponsored && <span className="sponsored-badge">Sponsored</span>}
        </p>
      </div>

      <dl className="fact-list">
        {facts
          .filter(([, v]) => v)
          .map(([label, value]) => (
            <div key={label} className="fact">
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
      </dl>

      {job.skills.length > 0 && (
        <section aria-labelledby="skills-heading">
          <h2 id="skills-heading">Skills</h2>
          <ul className="skill-list">
            {job.skills.map((s) => (
              <li key={s.name}>
                {s.name}
                {s.is_required && <span className="skill-required"> (required)</span>}
              </li>
            ))}
          </ul>
        </section>
      )}

      {job.description && (
        <section aria-labelledby="desc-heading">
          <h2 id="desc-heading">Description</h2>
          <p className="prewrap">{job.description}</p>
        </section>
      )}

      {job.requirements && (
        <section aria-labelledby="req-heading">
          <h2 id="req-heading">Requirements</h2>
          <p className="prewrap">{job.requirements}</p>
        </section>
      )}

      <section className="apply-section" aria-labelledby="apply-heading">
        <h2 id="apply-heading">Apply</h2>
        <ApplyButton jobId={job.id} company={job.company} />
      </section>
    </div>
  );
}
