import { onlineManager } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../../../lib/api";
import { makeSeat } from "../../../test/imports";
import { renderWithProviders } from "../../../test/render";
import type { ImportedSeat } from "../../../types";
import { OfficerApprovalList } from "./OfficerApprovalList";

/** Answers with these seats, 25 on a page like the server. A decision takes them off the list. */
function stubSeats(seats: ImportedSeat[]) {
  let waiting = seats;
  vi.spyOn(api.imports, "seats").mockImplementation(async (page) => ({
    count: waiting.length,
    next: waiting.length > page * 25 ? "next" : null,
    results: waiting.slice((page - 1) * 25, page * 25),
  }));
  return vi.spyOn(api.imports, "decideSeats").mockImplementation(async ({ seat_ids, approve }) => {
    const decided = waiting.filter((seat) => seat_ids.includes(seat.id));
    waiting = waiting.filter((seat) => !seat_ids.includes(seat.id));
    return decided.map((seat) => ({ ...seat, outcome: approve ? "appointed" : "declined" }));
  });
}

beforeEach(() => {
  // The bar with the buttons measures itself, and jsdom has no layout to measure.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  onlineManager.setOnline(true);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("OfficerApprovalList", () => {
  it("shows who gets which seat until when, and chooses nobody", async () => {
    stubSeats([
      makeSeat(1),
      makeSeat(2, { officer_title: "", term_name: "", ends_on: null, has_signed_in: false }),
    ]);
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);

    const first = await screen.findByRole("checkbox", { name: /Person 1/ });
    expect(first).not.toBeChecked();
    expect(first).toHaveAccessibleName(
      /^Person 1.*President, Chess Circle.*From CampusGroups · Spring 2027 · Ends 31 May 2027$/,
    );
    expect(screen.getByRole("checkbox", { name: /Person 2/ })).toHaveAccessibleName(
      /^Person 2.*Officer, Chess Circle.*From CampusGroups · No end date · Not signed in yet$/,
    );
    expect(screen.getByRole("button", { name: "Approve officers" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Decline" })).toBeDisabled();
  });

  it("approves the chosen seats and gives the reason for one that was skipped", async () => {
    const decide = stubSeats([makeSeat(1), makeSeat(2), makeSeat(3)]);
    decide.mockImplementationOnce(async () => {
      stubSeats([makeSeat(3)]);
      return [
        makeSeat(1, { outcome: "appointed" }),
        makeSeat(2, {
          outcome: "skipped",
          skip_reason: "The end of an officer's seat cannot be in the past.",
        }),
      ];
    });
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);

    await userEvent.click(await screen.findByRole("checkbox", { name: /Person 1/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Person 2/ }));
    await userEvent.click(screen.getByRole("button", { name: "Approve 2 officers" }));

    expect(await screen.findByText("1 officer seat approved")).toBeVisible();
    expect(decide).toHaveBeenCalledWith({ seat_ids: [1, 2], approve: true });
    expect(screen.getByText("1 seat was not approved:")).toBeVisible();
    expect(
      screen.getByText(
        "Person 2, Chess Circle: The end of an officer's seat cannot be in the past.",
      ),
    ).toBeVisible();
    expect(screen.getByText("1 officer seat approved").closest("[tabindex]")).toHaveFocus();
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: /Person 1/ })).toBeNull());
    expect(screen.getByRole("checkbox", { name: /Person 3/ })).not.toBeChecked();
  });

  it("does not claim a decision that a colleague made first", async () => {
    const decide = stubSeats([makeSeat(1), makeSeat(2)]);
    decide.mockResolvedValueOnce([makeSeat(1, { outcome: "declined" })]);
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);

    await userEvent.click(await screen.findByRole("checkbox", { name: "Choose all 2" }));
    await userEvent.click(screen.getByRole("button", { name: "Approve 2 officers" }));

    expect(await screen.findByText("No officer seat was approved")).toBeVisible();
    expect(
      screen.getByText("Person 1, Chess Circle: A colleague declined it before."),
    ).toBeVisible();
    expect(screen.getByText("1 seat no longer exists.")).toBeVisible();
  });

  it("says how many seats were not saved, and keeps them chosen for another try", async () => {
    const decide = stubSeats([makeSeat(1), makeSeat(2), makeSeat(3)]);
    decide.mockImplementationOnce(async () => {
      stubSeats([makeSeat(2), makeSeat(3)]);
      return [makeSeat(1, { outcome: "appointed" }), makeSeat(2), makeSeat(3)];
    });
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);

    await userEvent.click(await screen.findByRole("checkbox", { name: "Choose all 3" }));
    await userEvent.click(screen.getByRole("button", { name: "Approve 3 officers" }));

    expect(await screen.findByText("1 officer seat approved")).toBeVisible();
    expect(screen.getByText("2 seats were not saved and still wait. Try again.")).toBeVisible();
    expect(screen.queryByText(/not approved/)).toBeNull();
    expect(await screen.findByRole("button", { name: "Approve 2 officers" })).toBeEnabled();
  });

  it("sends at most 200 seats, and shows the next ones afterwards", async () => {
    const decide = stubSeats(Array.from({ length: 210 }, (_, index) => makeSeat(index + 1)));
    renderWithProviders(<OfficerApprovalList headingLevel={1} />);

    expect(await screen.findByText(/These are the first 200 of 210 seats/)).toBeVisible();
    await userEvent.click(screen.getByRole("checkbox", { name: "Choose all 200" }));
    await userEvent.click(screen.getByRole("button", { name: "Decline" }));

    expect(await screen.findByText("200 officer seats declined")).toBeVisible();
    expect(decide.mock.calls[0]?.[0].seat_ids).toHaveLength(200);
    expect(await screen.findByRole("checkbox", { name: /Person 201/ })).toBeVisible();
    expect(await screen.findByRole("checkbox", { name: "Choose all 10" })).not.toBeChecked();
  });

  it("loads the list again after a failed decision, and says that a part can be done", async () => {
    const decide = stubSeats([makeSeat(1), makeSeat(2)]);
    decide.mockImplementationOnce(async () => {
      stubSeats([makeSeat(2)]);
      throw new ApiError(503, undefined, undefined, "Down.");
    });
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);

    await userEvent.click(await screen.findByRole("checkbox", { name: "Choose all 2" }));
    await userEvent.click(screen.getByRole("button", { name: "Approve 2 officers" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The server cannot answer right now.");
    expect(alert).toHaveTextContent("Some seats may be decided already. Check the list.");
    expect(alert).not.toHaveTextContent("not saved");
    expect(screen.queryByRole("checkbox", { name: /Person 1/ })).toBeNull();
    expect(screen.getByRole("checkbox", { name: /Person 2/ })).toBeChecked();
  });

  it("still says so in a section whose list is empty afterwards", async () => {
    const decide = stubSeats([makeSeat(1)]);
    decide.mockImplementationOnce(async () => {
      stubSeats([]);
      throw new ApiError(503, undefined, undefined, "Down.");
    });
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);

    await userEvent.click(await screen.findByRole("checkbox", { name: /Person 1/ }));
    await userEvent.click(screen.getByRole("button", { name: "Approve 1 officer" }));

    expect(await screen.findByText(/^Some seats may be decided already/)).toBeVisible();
    expect(screen.getByText("No officer seats wait")).toBeVisible();
  });

  it("does not keep a decision for later when there is no connection", async () => {
    const decide = stubSeats([makeSeat(1)]);
    decide.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    renderWithProviders(<OfficerApprovalList headingLevel={2} />);
    await userEvent.click(await screen.findByRole("checkbox", { name: /Person 1/ }));
    onlineManager.setOnline(false);
    await userEvent.click(screen.getByRole("button", { name: "Approve 1 officer" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Check your connection");
  });

  it("is an empty page, but no empty section, when nothing waits", async () => {
    stubSeats([]);
    const { unmount } = renderWithProviders(<OfficerApprovalList headingLevel={1} />);
    expect(await screen.findByText("No officer seats wait")).toBeVisible();
    unmount();

    renderWithProviders(<OfficerApprovalList headingLevel={2} />);
    await waitFor(() => expect(api.imports.seats).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("heading")).toBeNull();
  });
});
