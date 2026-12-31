/** Typed endpoint wrappers around apiFetch. */

import { apiFetch } from "./client";
import type {
  ApplyResponse,
  AuthUser,
  JobDetail,
  JobFilters,
  MatchDetail,
  MatchFeedResponse,
  Paginated,
  JobSummary,
} from "./types";

export function fetchJobs(
  page: number,
  pageSize: number,
  filters: JobFilters
): Promise<Paginated<JobSummary>> {
  return apiFetch<Paginated<JobSummary>>("/jobs/", {
    params: {
      page: String(page),
      page_size: String(pageSize),
      ...filters,
    },
  });
}

export function fetchJobDetail(id: number): Promise<JobDetail> {
  return apiFetch<JobDetail>(`/jobs/${id}/`);
}

export function applyToJob(id: number): Promise<ApplyResponse> {
  return apiFetch<ApplyResponse>(`/jobs/${id}/apply/`, { method: "POST" });
}

export function fetchMatchFeed(
  page: number,
  pageSize: number
): Promise<MatchFeedResponse> {
  return apiFetch<MatchFeedResponse>("/me/matches/", {
    params: { page: String(page), page_size: String(pageSize) },
  });
}

export function fetchMatchDetail(jobId: number): Promise<MatchDetail> {
  return apiFetch<MatchDetail>(`/me/matches/${jobId}/`);
}

export function login(email: string, password: string): Promise<unknown> {
  return apiFetch("/auth/login/", {
    method: "POST",
    body: { email, password },
  });
}

export function register(
  email: string,
  password: string,
  firstName: string,
  lastName: string
): Promise<AuthUser> {
  return apiFetch<AuthUser>("/auth/register/", {
    method: "POST",
    body: {
      email,
      password,
      first_name: firstName,
      last_name: lastName,
    },
  });
}

export function logout(): Promise<void> {
  return apiFetch<void>("/auth/logout/", { method: "POST" });
}

/** Probe auth state: a cheap authenticated endpoint. */
export async function checkSession(): Promise<boolean> {
  try {
    await apiFetch<MatchFeedResponse>("/me/matches/", {
      params: { page: "1", page_size: "1" },
    });
    return true;
  } catch {
    return false;
  }
}
