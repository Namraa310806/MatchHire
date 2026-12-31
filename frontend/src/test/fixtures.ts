import type {
  JobDetail,
  JobSummary,
  MatchDetail,
  MatchFeedResponse,
} from "../api/types";

export const jobSummary: JobSummary = {
  id: 42,
  title: "Backend Engineer",
  company: "Acme Corp",
  location: "Bangalore",
  remote_type: "hybrid",
  role_type: "full-time",
  experience_min_years: 0,
  experience_max_years: null,
  salary_min: 300000,
  salary_max: 500000,
  salary_currency: "INR",
  posted_date: "2026-12-01",
  is_sponsored: false,
  application_url: "https://acme.example/apply/42",
};

export const jobDetail: JobDetail = {
  ...jobSummary,
  description: "Build reliable services.",
  requirements: "Python, Django",
  skills: [
    { name: "Python", is_required: true },
    { name: "Django", is_required: true },
  ],
};

export const matchDetail: MatchDetail = {
  ...jobDetail,
  match: {
    formula:
      "match_score = 0.50 * skill_similarity + 0.30 * experience_match + 0.20 * keyword_overlap",
    organic_score: 0.82,
    match_percentage: 82,
    components: [
      {
        key: "skill_similarity",
        label: "Skill similarity",
        weight: 0.5,
        value: 0.9,
        available: true,
      },
      {
        key: "experience_match",
        label: "Experience match",
        weight: 0.3,
        value: 0.7,
        available: true,
      },
      {
        key: "keyword_overlap",
        label: "Domain keyword overlap",
        weight: 0.2,
        value: null,
        available: false,
      },
    ],
    sponsorship: {
      is_sponsored: false,
      boost: null,
      boost_applied: false,
    },
    computed_at: "2026-12-30T10:00:00+00:00",
  },
};

export function feedResponse(
  overrides: Partial<MatchFeedResponse> = {}
): MatchFeedResponse {
  return {
    status: "ready",
    count: 1,
    next: null,
    previous: null,
    results: [{ ...jobSummary, match_percentage: 82 }],
    ...overrides,
  };
}
