import { screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import MatchDetailPage from "./MatchDetailPage";
import { fetchMatchDetail } from "../api/endpoints";
import { ApiError } from "../api/client";
import { renderAt } from "../test/helpers";
import { matchDetail } from "../test/fixtures";

vi.mock("../api/endpoints", () => ({
  fetchMatchDetail: vi.fn(),
  applyToJob: vi.fn(),
}));

const mockFetch = vi.mocked(fetchMatchDetail);

describe("MatchDetailPage", () => {
  beforeEach(() => {
    mockFetch.mockReset();
  });

  it("renders job info and match explanation", async () => {
    mockFetch.mockResolvedValue(matchDetail);
    renderAt(<MatchDetailPage />, "/matches/42", "/matches/:jobId");
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("82%")).toBeInTheDocument();
    expect(screen.getByText("Skill similarity")).toBeInTheDocument();
    expect(screen.getByText("Experience match")).toBeInTheDocument();
    expect(screen.getByText("Domain keyword overlap")).toBeInTheDocument();
    expect(
      screen.getByText("Not computed for this match")
    ).toBeInTheDocument();
  });

  it("shows sponsorship note when sponsored and boost applied", async () => {
    mockFetch.mockResolvedValue({
      ...matchDetail,
      is_sponsored: true,
      match: {
        ...matchDetail.match,
        sponsorship: {
          is_sponsored: true,
          boost: "0.10",
          boost_applied: true,
        },
      },
    });
    renderAt(<MatchDetailPage />, "/matches/42", "/matches/:jobId");
    expect(await screen.findByText(/This listing is sponsored/)).toBeInTheDocument();
    expect(screen.getByText(/placement boost 0.10/)).toBeInTheDocument();
  });

  it("shows 404-style message when no match exists", async () => {
    mockFetch.mockRejectedValue(new ApiError(404, "Not found."));
    renderAt(<MatchDetailPage />, "/matches/42", "/matches/:jobId");
    expect(
      await screen.findByText(/couldn't find a match for this job/i)
    ).toBeInTheDocument();
  });
});
