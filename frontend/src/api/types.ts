/** API response types — mirror docs/CANDIDATE_API.md exactly. */

export interface JobSummary {
  id: number;
  title: string;
  company: string;
  location: string | null;
  remote_type: string | null;
  role_type: string | null;
  experience_min_years: number | null;
  experience_max_years: number | null;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  posted_date: string | null;
  is_sponsored: boolean;
  application_url: string;
}

export interface JobSkill {
  name: string;
  is_required: boolean;
}

export interface JobDetail extends JobSummary {
  description: string | null;
  requirements: string | null;
  skills: JobSkill[];
}

export interface Paginated<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export type MatchFeedStatus = "ready" | "pending";

export interface MatchFeedItem extends JobSummary {
  match_percentage: number;
}

export interface MatchFeedResponse extends Paginated<MatchFeedItem> {
  status: MatchFeedStatus;
}

export interface MatchComponent {
  key: string;
  label: string;
  weight: number;
  value: number | null;
  available: boolean;
}

export interface MatchExplanation {
  formula: string;
  organic_score: number;
  match_percentage: number;
  components: MatchComponent[];
  sponsorship: {
    is_sponsored: boolean;
    boost: string | null;
    boost_applied: boolean;
  };
  computed_at: string | null;
}

export interface MatchDetail extends JobDetail {
  match: MatchExplanation;
}

export interface JobFilters {
  q?: string;
  company?: string;
  location?: string;
  remote_type?: string;
  role_type?: string;
  skills?: string;
  min_experience_years?: string;
  salary_min?: string;
  salary_max?: string;
}

export interface ApplyResponse {
  application_url: string;
}

export interface AuthUser {
  id: number;
  email: string;
  first_name: string;
  last_name: string;
}
