import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../lib/api";
import { renderWithProviders } from "../../test/render";
import type { RecordShare } from "../../types";
import { RecordShareSection } from "./RecordShareSection";

const share: RecordShare = {
  id: "share-1",
  created_on: "2026-11-03",
  expires_on: "2026-12-03",
  include_unlisted: false,
};

const includeUnlisted = () =>
  screen.getByRole("checkbox", { name: "Include unlisted clubs and members-only events" });

describe("RecordShareSection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api.record, "listShares").mockResolvedValue([]);
  });

  it("leaves unlisted clubs out unless the student ticks the box", async () => {
    const createShare = vi
      .spyOn(api.record, "createShare")
      .mockImplementation(async ({ include_unlisted }) => ({
        ...share,
        include_unlisted,
        path: "/record/token",
      }));
    const user = userEvent.setup();
    renderWithProviders(<RecordShareSection />);

    expect(includeUnlisted()).not.toBeChecked();
    expect(includeUnlisted()).toHaveAccessibleDescription(
      /leaves out those clubs, .* and any badge you could not earn without them\.$/,
    );
    await user.click(screen.getByRole("button", { name: "Make link" }));
    await screen.findByText("Your new link");
    expect(createShare).toHaveBeenLastCalledWith({ expires_in_days: 30, include_unlisted: false });
    expect(screen.getByText("Leaves out unlisted clubs and members-only events")).toBeVisible();

    await user.click(includeUnlisted());
    // The box is for the next link. The one just made still says what it shows.
    expect(screen.getByText("Leaves out unlisted clubs and members-only events")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Make link" }));
    await screen.findByText("Includes unlisted clubs and members-only events");
    expect(createShare).toHaveBeenLastCalledWith({ expires_in_days: 30, include_unlisted: true });
  });

  it("says what each live link shows", async () => {
    vi.spyOn(api.record, "listShares").mockResolvedValue([
      share,
      { ...share, id: "share-2", include_unlisted: true },
    ]);
    renderWithProviders(<RecordShareSection />);

    const rows = await screen.findAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Leaves out unlisted clubs and members-only events");
    expect(rows[1]).toHaveTextContent("Includes unlisted clubs and members-only events");
  });
});
