import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ApplyButton from "./ApplyButton";
import { applyToJob } from "../api/endpoints";
import { ApiError } from "../api/client";
import { renderAt } from "../test/helpers";

vi.mock("../api/endpoints", () => ({
  applyToJob: vi.fn(),
}));

const mockApply = vi.mocked(applyToJob);

describe("ApplyButton", () => {
  beforeEach(() => {
    mockApply.mockReset();
    vi.stubGlobal("open", vi.fn());
  });

  it("requires confirmation and opens the backend-returned URL", async () => {
    mockApply.mockResolvedValue({
      application_url: "https://acme.example/apply/42?src=mh",
    });
    renderAt(<ApplyButton jobId={42} company="Acme Corp" />, "/", "/");

    await userEvent.click(
      screen.getByRole("button", { name: "Apply on company site" })
    );
    expect(
      screen.getByText(/you'll be taken to/i)
    ).toBeInTheDocument();
    expect(mockApply).not.toHaveBeenCalled();

    await userEvent.click(
      screen.getByRole("button", { name: "Continue to application" })
    );
    await waitFor(() => expect(mockApply).toHaveBeenCalledWith(42));
    expect(window.open).toHaveBeenCalledWith(
      "https://acme.example/apply/42?src=mh",
      "_blank",
      "noopener,noreferrer"
    );
  });

  it("cancel returns to idle without calling the API", async () => {
    renderAt(<ApplyButton jobId={42} company="Acme Corp" />, "/", "/");
    await userEvent.click(
      screen.getByRole("button", { name: "Apply on company site" })
    );
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mockApply).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Apply on company site" })
    ).toBeInTheDocument();
  });

  it("shows API errors and allows retry", async () => {
    mockApply.mockRejectedValue(new ApiError(429, "Rate limit exceeded."));
    renderAt(<ApplyButton jobId={42} company="Acme Corp" />, "/", "/");
    await userEvent.click(
      screen.getByRole("button", { name: "Apply on company site" })
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Continue to application" })
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Rate limit exceeded."
    );
    expect(window.open).not.toHaveBeenCalled();
  });

  it("prevents double submission while pending", async () => {
    let resolve: (v: { application_url: string }) => void = () => {};
    mockApply.mockReturnValue(
      new Promise((r) => {
        resolve = r;
      })
    );
    renderAt(<ApplyButton jobId={42} company="Acme Corp" />, "/", "/");
    await userEvent.click(
      screen.getByRole("button", { name: "Apply on company site" })
    );
    const btn = screen.getByRole("button", { name: "Continue to application" });
    await userEvent.click(btn);
    await userEvent.click(btn);
    expect(mockApply).toHaveBeenCalledTimes(1);
    resolve({ application_url: "https://acme.example/apply" });
    await waitFor(() => expect(window.open).toHaveBeenCalled());
  });
});
