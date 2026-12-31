/**
 * Centralized API client for the MatchHire backend.
 *
 * Transport (Decision 8): browser clients authenticate via httpOnly JWT
 * cookies (`credentials: "include"`). Unsafe requests are CSRF-protected:
 * Django validates `X-CSRFToken` against the `csrftoken` cookie. On a 401
 * the client attempts one cookie refresh (`POST /api/auth/cookie/refresh/`)
 * and retries the original request once before giving up.
 */

/// <reference types="vite/client" />

export const API_BASE: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail || `Request failed with status ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export class AuthError extends ApiError {
  constructor(detail = "Authentication required.") {
    super(401, detail);
    this.name = "AuthError";
  }
}

function getCookie(name: string): string | null {
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.split("=").slice(1).join("=")) : null;
}

function buildHeaders(method: string, body: unknown): HeadersInit {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (!SAFE_METHODS.has(method)) {
    const csrf = getCookie("csrftoken");
    if (csrf) headers["X-CSRFToken"] = csrf;
  }
  return headers;
}

async function parseError(res: Response): Promise<ApiError> {
  let detail = `Request failed with status ${res.status}`;
  try {
    const data: unknown = await res.json();
    if (data && typeof data === "object") {
      const obj = data as Record<string, unknown>;
      if (typeof obj.detail === "string") detail = obj.detail;
      else if (Array.isArray(obj.detail)) detail = obj.detail.join(" ");
      else if (typeof obj.errors === "object" && obj.errors) {
        detail = Object.values(obj.errors as Record<string, unknown>)
          .flat()
          .join(" ");
      }
    }
  } catch {
    // Non-JSON error body — keep the generic message.
  }
  return new ApiError(res.status, detail);
}

let refreshPromise: Promise<boolean> | null = null;

async function tryRefresh(): Promise<boolean> {
  // Single-flight: concurrent 401s share one refresh attempt.
  refreshPromise ??= (async () => {
    try {
      const res = await fetch(`${API_BASE}/api/auth/cookie/refresh/`, {
        method: "POST",
        credentials: "include",
        headers: buildHeaders("POST", undefined),
      });
      return res.ok;
    } catch {
      return false;
    } finally {
      // Clear on next microtask so a burst of 401s still shares this attempt.
      setTimeout(() => {
        refreshPromise = null;
      }, 0);
    }
  })();
  return refreshPromise;
}

export async function apiFetch<T>(
  path: string,
  options: { method?: string; body?: unknown; params?: Record<string, string | undefined> } = {}
): Promise<T> {
  const method = options.method ?? "GET";
  const search = new URLSearchParams();
  if (options.params) {
    for (const [key, value] of Object.entries(options.params)) {
      if (value !== undefined && value !== "") search.set(key, value);
    }
  }
  const query = search.toString();
  const url = `${API_BASE}/api${path}${query ? `?${query}` : ""}`;

  const doRequest = () =>
    fetch(url, {
      method,
      credentials: "include",
      headers: buildHeaders(method, options.body),
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });

  let res = await doRequest();

  if (res.status === 401 && !path.startsWith("/auth/")) {
    // Attempt one silent refresh, then retry once.
    if (await tryRefresh()) {
      res = await doRequest();
    }
  }

  if (res.status === 401) throw new AuthError();
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}
