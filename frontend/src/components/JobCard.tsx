import type { JobSummary } from "../api/types";
import { formatDate, formatExperience, formatRemote, formatRole, formatSalary } from "../utils/format";

interface Props {
  job: JobSummary;
  matchPercentage?: number;
  to: string;
}

export default function JobCard({ job, matchPercentage, to }: Props) {
  const salary = formatSalary(job.salary_min, job.salary_max, job.salary_currency);
  const experience = formatExperience(job.experience_min_years, job.experience_max_years);
  const posted = formatDate(job.posted_date);
  const meta = [formatRemote(job.remote_type), formatRole(job.role_type), salary, experience, posted]
    .filter(Boolean)
    .join(" · ");

  return (
    <li className="job-card">
      <div className="job-card-main">
        <h3 className="job-title">
          <a href={to}>{job.title}</a>
        </h3>
        <p className="job-company">{job.company}</p>
        {job.location && <p className="job-location">{job.location}</p>}
        {meta && <p className="job-meta">{meta}</p>}
      </div>
      <div className="job-card-side">
        {matchPercentage !== undefined && (
          <span
            className="match-badge"
            title="Organic relevance score — sponsorship is not included"
          >
            {matchPercentage.toFixed(0)}% match
          </span>
        )}
        {job.is_sponsored && (
          <span className="sponsored-badge">Sponsored</span>
        )}
      </div>
    </li>
  );
}
