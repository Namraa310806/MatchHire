import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch, ApiError, AuthError } from "./client";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("apiFetch", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    // jsdom has no real cookie jar; set a CSRF cookie directly.
    document.cookie = "csrftoken=test-csrf-token";
  });

  afterEach(() => {
    document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("sends credentials and CSRF header on unsafe methods", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse(200, { ok: true }));

    await apiFetch("/jobs/1/apply/", { method: "POST", body: {} });

    const [, init] = spy.mock.calls[0];
    expect(init?.credentials).toBe("include");
    expect((init?.headers as Record<string, string>)["X-CSRFToken"]).toBe(
      "test-csrf-token"
    );
  });

  it("does not send CSRF header on GET", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse(200, { results: [] }));

    await apiFetch("/jobs/");
    const [, init] = spy.mock.calls[0];
    expect(
      (init?.headers as Record<string, string>)["X-CSRFToken"]
    ).toBeUndefined();
  });

  it("refreshes once on 401 and retries the request", async () => {
    const spy = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/auth/cookie/refresh/")) {
        return Promise.resolve(jsonResponse(200, { detail: "ok" }));
      }
      // First jobs call 401s, retry succeeds.
      const calls = spy.mock.calls.filter((c) =>
        String(c[0]).includes("/jobs/")
      ).length;
      return Promise.resolve(
        calls === 1 ? jsonResponse(401, {}) : jsonResponse(200, { ok: true })
      );
    });

    const result = await apiFetch<{ ok: boolean }>("/jobs/");
    expect(result.ok).toBe(true);
    expect(spy).toHaveBeenCalledTimes(3); // jobs, refresh, jobs retry
  });

  it("throws AuthError when refresh fails", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/auth/cookie/refresh/")) {
        return Promise.resolve(jsonResponse(401, { detail: "expired" }));
      }
      return Promise.resolve(jsonResponse(401, {}));
    });

    await expect(apiFetch("/jobs/")).rejects.toBeInstanceOf(AuthError);
  });

  it("surfaces API error detail", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse(400, { detail: "remote_type must be one of: on-site, remote, hybrid" })
    );
    await expect(apiFetch("/jobs/")).rejects.toMatchObject({
      status: 400,
      detail: "remote_type must be one of: on-site, remote, hybrid",
    } satisfies Partial<ApiError>);
  });

  it("appends query params and skips empty values", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse(200, {}));
    await apiFetch("/jobs/", {
      params: { q: "django", company: "", location: undefined, page: "2" },
    });
    expect(String(spy.mock.calls[0][0])).toContain("q=django");
    expect(String(spy.mock.calls[0][0])).toContain("page=2");
    expect(String(spy.mock.calls[0][0])).not.toContain("company");
    expect(String(spy.mock.calls[0][0])).not.toContain("location");
  });
});
