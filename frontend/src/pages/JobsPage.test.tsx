import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import JobsPage from "./JobsPage";
import { fetchJobs } from "../api/endpoints";
import { ApiError } from "../api/client";
import { renderAt } from "../test/helpers";
import { jobSummary } from "../test/fixtures";

vi.mock("../api/endpoints", () => ({
  fetchJobs: vi.fn(),
}));

const mockFetchJobs = vi.mocked(fetchJobs);

describe("JobsPage", () => {
  beforeEach(() => {
    mockFetchJobs.mockReset();
  });

  it("renders jobs from the API", async () => {
    mockFetchJobs.mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [jobSummary],
    });
    renderAt(<JobsPage />, "/jobs", "/jobs");
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("Acme Corp")).toBeInTheDocument();
    expect(screen.getByText("1 job found")).toBeInTheDocument();
  });

  it("shows a loading state then populated list", async () => {
    let resolve: (v: unknown) => void = () => {};
    mockFetchJobs.mockReturnValue(
      new Promise((r) => {
        resolve = r;
      }) as never
    );
    renderAt(<JobsPage />, "/jobs", "/jobs");
    expect(screen.getByRole("status", { name: "Loading" })).toBeInTheDocument();
    resolve({ count: 0, next: null, previous: null, results: [] });
    expect(await screen.findByText("No jobs match your filters")).toBeInTheDocument();
  });

  it("shows empty state", async () => {
    mockFetchJobs.mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    renderAt(<JobsPage />, "/jobs", "/jobs");
    expect(await screen.findByText("No jobs match your filters")).toBeInTheDocument();
  });

  it("shows error state with retry", async () => {
    mockFetchJobs.mockRejectedValue(new ApiError(500, "Server exploded"));
    renderAt(<JobsPage />, "/jobs", "/jobs");
    expect(await screen.findByRole("alert")).toHaveTextContent("Server exploded");
    mockFetchJobs.mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [jobSummary],
    });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
  });

  it("applies search and filters via query params", async () => {
    mockFetchJobs.mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [jobSummary],
    });
    renderAt(<JobsPage />, "/jobs", "/jobs");
    await screen.findByText("Backend Engineer");

    await userEvent.type(screen.getByLabelText("Search jobs"), "django");
    await userEvent.type(screen.getByLabelText("Company"), "acme");
    await userEvent.selectOptions(screen.getByLabelText("Work mode"), "remote");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() =>
      expect(mockFetchJobs).toHaveBeenLastCalledWith(
        1,
        20,
        expect.objectContaining({ q: "django", company: "acme", remote_type: "remote" })
      )
    );
  });

  it("resets filters", async () => {
    mockFetchJobs.mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [jobSummary],
    });
    renderAt(<JobsPage />, "/jobs", "/jobs");
    await screen.findByText("Backend Engineer");
    await userEvent.type(screen.getByLabelText("Company"), "acme");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(mockFetchJobs).toHaveBeenLastCalledWith(1, 20, { company: "acme" })
    );
    await userEvent.click(screen.getByRole("button", { name: "Reset" }));
    await waitFor(() =>
      expect(mockFetchJobs).toHaveBeenLastCalledWith(1, 20, {})
    );
  });

  it("paginates and preserves filters", async () => {
    mockFetchJobs.mockImplementation((page) =>
      Promise.resolve({
        count: 40,
        next: page === 1 ? "/api/jobs/?page=2" : null,
        previous: page === 2 ? "/api/jobs/?page=1" : null,
        results: [jobSummary],
      }) as never
    );
    renderAt(<JobsPage />, "/jobs", "/jobs");
    await screen.findByText("Backend Engineer");
    await userEvent.type(screen.getByLabelText("Location"), "bangalore");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(mockFetchJobs).toHaveBeenLastCalledWith(1, 20, { location: "bangalore" })
    );
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(mockFetchJobs).toHaveBeenLastCalledWith(2, 20, { location: "bangalore" })
    );
  });
});
