import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchMatchDetail } from "../api/endpoints";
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

export default function MatchDetailPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const id = Number(jobId);

  const query = useQuery({
    queryKey: ["match", id],
    queryFn: () => fetchMatchDetail(id),
    enabled: Number.isInteger(id) && id > 0,
    retry: false,
  });

  if (query.isPending) return <LoadingSkeleton lines={6} />;
  if (query.isError || !query.data) {
    return (
      <div className="page">
        <ErrorState
          message={
            query.error instanceof ApiError && query.error.status === 404
              ? "We couldn't find a match for this job. It may no longer be available."
              : "Could not load this match. Please try again."
          }
          onRetry={query.error instanceof ApiError && query.error.status === 404 ? undefined : () => query.refetch()}
        />
        <p>
          <Link to="/matches">← Back to matches</Link>
        </p>
      </div>
    );
  }

  const job = query.data;
  const match = job.match;
  const salary = formatSalary(job.salary_min, job.salary_max, job.salary_currency);
  const experience = formatExperience(job.experience_min_years, job.experience_max_years);
  const posted = formatDate(job.posted_date);
  const computedAt = formatDate(match.computed_at);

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
        <Link to="/matches">← Back to matches</Link>
      </p>
      <div className="page-header">
        <h1>{job.title}</h1>
        <p className="page-subtitle">
          {job.company}
          {match.sponsorship.is_sponsored && (
            <span className="sponsored-badge">Sponsored</span>
          )}
        </p>
      </div>

      <section className="match-panel" aria-labelledby="match-heading">
        <h2 id="match-heading">Your match</h2>
        <p className="match-score">
          <strong>{match.match_percentage.toFixed(0)}%</strong> organic
          relevance
          {computedAt && <span className="match-date"> · computed {computedAt}</span>}
        </p>
        <p className="match-formula">{match.formula}</p>

        {match.sponsorship.is_sponsored && (
          <p className="sponsor-note">
            This listing is sponsored
            {match.sponsorship.boost_applied
              ? ` (placement boost ${match.sponsorship.boost})`
              : ""}
            . Sponsorship affects listing placement only — your match
            percentage above is your organic relevance score.
          </p>
        )}

        <ul className="component-list">
          {match.components.map((c) => (
            <li key={c.key} className="component">
              <div className="component-head">
                <span className="component-label">{c.label}</span>
                <span className="component-weight">weight {Math.round(c.weight * 100)}%</span>
              </div>
              {c.available && c.value !== null ? (
                <div
                  className="component-bar"
                  role="progressbar"
                  aria-valuenow={Math.round(c.value * 100)}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-label={`${c.label}: ${Math.round(c.value * 100)}%`}
                >
                  <div
                    className="component-bar-fill"
                    style={{ width: `${Math.round(c.value * 100)}%` }}
                  />
                </div>
              ) : (
                <p className="component-unavailable">Not computed for this match</p>
              )}
            </li>
          ))}
        </ul>
      </section>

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
          <h2 id="skills-heading">Skills this job asks for</h2>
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
