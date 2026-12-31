import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import MatchesPage from "./MatchesPage";
import { fetchMatchFeed } from "../api/endpoints";
import { ApiError } from "../api/client";
import { renderAt } from "../test/helpers";
import { feedResponse, jobSummary } from "../test/fixtures";

vi.mock("../api/endpoints", () => ({
  fetchMatchFeed: vi.fn(),
}));

const mockFetch = vi.mocked(fetchMatchFeed);

describe("MatchesPage", () => {
  beforeEach(() => {
    mockFetch.mockReset();
  });

  it("renders a ready feed with match percentages", async () => {
    mockFetch.mockResolvedValue(feedResponse());
    renderAt(<MatchesPage />, "/matches", "/matches");
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("82% match")).toBeInTheDocument();
    expect(screen.getByText("1 match")).toBeInTheDocument();
    expect(screen.queryByText(/refreshing your matches/i)).not.toBeInTheDocument();
  });

  it("shows pending notice while matching is refreshing", async () => {
    mockFetch.mockResolvedValue(feedResponse({ status: "pending" }));
    renderAt(<MatchesPage />, "/matches", "/matches");
    expect(await screen.findByText(/refreshing your matches/i)).toBeInTheDocument();
    // Results from the last completed run are still shown.
    expect(screen.getByText("Backend Engineer")).toBeInTheDocument();
  });

  it("shows sponsored label distinctly from match percentage", async () => {
    mockFetch.mockResolvedValue(
      feedResponse({
        results: [{ ...jobSummary, is_sponsored: true, match_percentage: 61 }],
      })
    );
    renderAt(<MatchesPage />, "/matches", "/matches");
    expect(await screen.findByText("Sponsored")).toBeInTheDocument();
    expect(screen.getByText("61% match")).toBeInTheDocument();
  });

  it("shows empty state", async () => {
    mockFetch.mockResolvedValue(feedResponse({ count: 0, results: [] }));
    renderAt(<MatchesPage />, "/matches", "/matches");
    expect(await screen.findByText("No matches yet")).toBeInTheDocument();
  });

  it("shows error state with retry", async () => {
    mockFetch.mockRejectedValueOnce(new ApiError(500, "boom"));
    renderAt(<MatchesPage />, "/matches", "/matches");
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
    mockFetch.mockResolvedValue(feedResponse());
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
  });

  it("links match cards to the explanation page", async () => {
    mockFetch.mockResolvedValue(feedResponse());
    renderAt(<MatchesPage />, "/matches", "/matches");
    const link = await screen.findByRole("link", { name: "Backend Engineer" });
    expect(link).toHaveAttribute("href", "/matches/42");
  });

  it("handles pagination", async () => {
    mockFetch.mockImplementation((page) =>
      Promise.resolve(
        feedResponse({
          count: 40,
          next: page === 1 ? "/api/me/matches/?page=2" : null,
          previous: page === 2 ? "/api/me/matches/?page=1" : null,
        })
      )
    );
    renderAt(<MatchesPage />, "/matches", "/matches");
    await screen.findByText("Backend Engineer");
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(mockFetch).toHaveBeenLastCalledWith(2, 20);
  });
});
