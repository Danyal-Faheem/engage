import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BANNER_HIDDEN_MS, bannerHiddenKey } from "../../lib/setupHealth";
import { renderWithProviders } from "../../test/render";
import type { SetupCheck } from "../../types";
import { SetupHealthBanner } from "./SetupHealthBanner";

const answers = vi.fn<() => Promise<Response>>();

/** Lets the server answer with one finding for each level. */
function answerWith(...levels: SetupCheck["level"][]): void {
  answers.mockResolvedValue(
    Response.json({ checks: levels.map((level) => ({ level })), checklist: [] }),
  );
}

describe("SetupHealthBanner", () => {
  beforeEach(() => {
    window.localStorage.clear();
    answers.mockReset();
    vi.stubGlobal("fetch", answers);
  });

  afterEach(() => vi.unstubAllGlobals());

  it("counts failures only and links to the setup page", async () => {
    answerWith("fail", "warn", "fail", "ok", "info");

    renderWithProviders(<SetupHealthBanner userId="u1" />);

    expect(await screen.findByText("2 setup problems need attention")).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAttribute("href", "/manage/setup");
  });

  it("shows nothing when no check fails or the checks cannot load", async () => {
    answerWith("warn", "ok");
    const { container, unmount } = renderWithProviders(<SetupHealthBanner userId="u1" />);
    await waitFor(() => expect(answers).toHaveBeenCalledOnce());
    expect(container).toBeEmptyDOMElement();
    unmount();

    answers.mockResolvedValue(new Response(null, { status: 500 }));
    const second = renderWithProviders(<SetupHealthBanner userId="u1" />);
    await waitFor(() => expect(answers).toHaveBeenCalledTimes(2));
    expect(second.container).toBeEmptyDOMElement();
  });

  it("stays away for a week after somebody hides it, and only for them", async () => {
    answerWith("fail");
    const { container, unmount } = renderWithProviders(<SetupHealthBanner userId="u1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide for 7 days" }));
    expect(container).toBeEmptyDOMElement();
    unmount();

    answers.mockClear();
    renderWithProviders(<SetupHealthBanner userId="u1" />).unmount();
    expect(answers).not.toHaveBeenCalled();

    answerWith("fail");
    const other = renderWithProviders(<SetupHealthBanner userId="u2" />);
    expect(await screen.findByText("1 setup problem needs attention")).toBeInTheDocument();
    other.unmount();

    window.localStorage.setItem(bannerHiddenKey("u1"), String(Date.now() - BANNER_HIDDEN_MS));
    answerWith("fail");
    renderWithProviders(<SetupHealthBanner userId="u1" />);
    expect(await screen.findByText("1 setup problem needs attention")).toBeInTheDocument();
  });
});
