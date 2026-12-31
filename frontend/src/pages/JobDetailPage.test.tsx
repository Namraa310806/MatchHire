import { screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import JobDetailPage from "./JobDetailPage";
import { fetchJobDetail } from "../api/endpoints";
import { ApiError } from "../api/client";
import { renderAt } from "../test/helpers";
import { jobDetail } from "../test/fixtures";

vi.mock("../api/endpoints", () => ({
  fetchJobDetail: vi.fn(),
  applyToJob: vi.fn(),
}));

const mockFetch = vi.mocked(fetchJobDetail);

describe("JobDetailPage", () => {
  beforeEach(() => {
    mockFetch.mockReset();
  });

  it("renders job details", async () => {
    mockFetch.mockResolvedValue(jobDetail);
    renderAt(<JobDetailPage />, "/jobs/42", "/jobs/:id");
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("Build reliable services.")).toBeInTheDocument();
    expect(screen.getByText("Python")).toBeInTheDocument();
    expect(screen.getByText(/Apply on company site/)).toBeInTheDocument();
  });

  it("shows unavailable message for inactive job", async () => {
    mockFetch.mockRejectedValue(new ApiError(404, "Not found."));
    renderAt(<JobDetailPage />, "/jobs/42", "/jobs/:id");
    expect(
      await screen.findByText("This job is no longer available.")
    ).toBeInTheDocument();
  });
});
