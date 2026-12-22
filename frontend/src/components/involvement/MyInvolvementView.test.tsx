import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../lib/api";
import { renderWithProviders } from "../../test/render";
import type { Attendance, EventFeedbackState, Membership } from "../../types";
import { MyInvolvementView } from "./MyInvolvementView";

/** Opens My activity for a student whose only check-in was voided. */
function openWithVoidedCheckIn(feedback: Partial<EventFeedbackState>): void {
  vi.spyOn(api.events, "list").mockResolvedValue({ count: 0, results: [] } as never);
  vi.spyOn(api.involvement, "get").mockResolvedValue({
    memberships: [],
    registrations: [],
    attendances: [
      {
        id: "attendance-1",
        is_voided: true,
        checked_in_at: "2025-03-04T13:05:00Z",
        registration: {
          event: { id: "event-1", title: "Rover lab", organization: { name: "Robotics Society" } },
        },
      } as Attendance,
    ],
  });
  vi.spyOn(api.events, "feedback").mockResolvedValue({
    can_give: false,
    closes_at: "2025-03-18T15:00:00Z",
    rating: null,
    comment: "",
    ...feedback,
  });
  renderWithProviders(<MyInvolvementView />, { route: "/me" });
}

describe("MyInvolvementView imported history", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("says when the person joined a club, not when the membership was imported", async () => {
    vi.spyOn(api.events, "list").mockResolvedValue({ count: 0, results: [] } as never);
    vi.spyOn(api.involvement, "get").mockResolvedValue({
      memberships: [
        {
          id: "membership-1",
          role: "member",
          state: "active",
          organization: { name: "Chess Circle", slug: "chess-circle" },
          joined_on: "2023-09-01",
          created_at: "2026-12-22T10:00:00Z",
        } as Membership,
        {
          id: "membership-2",
          role: "member",
          state: "pending",
          organization: { name: "Film Society", slug: "film-society" },
          joined_on: null,
          created_at: "2026-12-22T10:00:00Z",
        } as Membership,
      ],
      registrations: [],
      attendances: [],
    });
    renderWithProviders(<MyInvolvementView />, { route: "/me" });

    const row = (await screen.findByRole("link", { name: "Chess Circle" })).closest("li");
    expect(row).toHaveTextContent(/Since .*2023/);
    const request = screen.getByRole("link", { name: "Film Society" }).closest("li");
    expect(request).not.toHaveTextContent(/Since|·/);
  });

  it("does not call imported attendance a check-in", async () => {
    const attended = (id: string, title: string, source: Attendance["source"]) =>
      ({
        id,
        source,
        is_voided: false,
        checked_in_at: "2025-03-04T13:05:00Z",
        registration: { event: { id, title, organization: { name: "Chess Circle" } } },
      }) as Attendance;
    vi.spyOn(api.events, "list").mockResolvedValue({ count: 0, results: [] } as never);
    vi.spyOn(api.involvement, "get").mockResolvedValue({
      memberships: [],
      registrations: [],
      attendances: [
        attended("event-1", "Old tournament", "imported"),
        attended("event-2", "New tournament", "engage"),
      ],
    });
    renderWithProviders(<MyInvolvementView />, { route: "/me" });

    const row = (await screen.findByRole("link", { name: "Old tournament" })).closest("li");
    expect(row).toHaveTextContent("Attendance imported");
    expect(row).not.toHaveTextContent("Checked in");
    expect(screen.getByRole("link", { name: "New tournament" }).closest("li")).toHaveTextContent(
      "Checked in",
    );
  });
});

describe("MyInvolvementView voided check-ins", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("links to the event while the student can still rate it", async () => {
    openWithVoidedCheckIn({ can_give: true });

    const link = await screen.findByRole("link", { name: "Rover lab" });
    expect(link).toHaveAttribute("href", "/events/event-1");
    expect(screen.getByText("Check-in removed. You can still rate this event.")).toBeVisible();
    expect(screen.getByText("0 clubs · 0 RSVPs · 0 attended")).toBeVisible();
  });

  it("leaves the event out when the student cannot rate it", async () => {
    openWithVoidedCheckIn({ can_give: false });

    expect(await screen.findByText("No attendance recorded.")).toBeVisible();
    await vi.waitFor(() => expect(api.events.feedback).toHaveBeenCalled());
    expect(screen.queryByText("Rover lab")).toBeNull();
  });
});
