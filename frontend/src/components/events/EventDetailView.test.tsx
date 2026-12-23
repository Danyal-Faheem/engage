import { screen } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../../lib/api";
import { renderWithProviders } from "../../test/render";
import type { Attendance, CampusEvent, EventFeedbackState, UserMe } from "../../types";
import { EventDetailView } from "./EventDetailView";

/** An event that ended in March 2025, as a student who attended sees it. */
const ENDED_EVENT: CampusEvent = {
  id: "event-1",
  organization: { id: "club-1", name: "Robotics Society", slug: "robotics" } as never,
  title: "Rover lab",
  description: "",
  category: "workshop",
  status: "published",
  audience: "campus",
  starts_at: "2025-03-04T13:00:00Z",
  ends_at: "2025-03-04T15:00:00Z",
  timezone: "UTC",
  location: "Lab 101",
  capacity: null,
  active_registrations_count: 1,
  waitlist_enabled: false,
  waitlist_count: 0,
};

/** Opens the event page at its own address. */
function openEventPage(): void {
  renderWithProviders(
    <Routes>
      <Route path="/events/:id" element={<EventDetailView />} />
    </Routes>,
    { route: "/events/event-1" },
  );
}

beforeEach(() => {
  // The action bar of an upcoming event measures itself, and jsdom has no layout to measure.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("EventDetailView of an imported event", () => {
  it("asks the officers for no feedback, because nobody can rate it", async () => {
    vi.spyOn(api.auth, "getMe").mockResolvedValue({ is_staff: false } as UserMe);
    vi.spyOn(api.events, "getDetail").mockResolvedValue({
      ...ENDED_EVENT,
      source: "imported",
      can_manage: true,
    });
    vi.spyOn(api.involvement, "get").mockResolvedValue({
      memberships: [],
      registrations: [],
      attendances: [],
    });
    const summary = vi.spyOn(api.events, "feedbackSummary");
    openEventPage();

    expect(await screen.findByRole("button", { name: "Officer tools" })).toBeVisible();
    expect(summary).not.toHaveBeenCalled();
  });

  it("says that the event and the attendance were imported, and claims no check-in", async () => {
    vi.spyOn(api.auth, "getMe").mockResolvedValue({ is_staff: false } as UserMe);
    vi.spyOn(api.events, "getDetail").mockResolvedValue({ ...ENDED_EVENT, source: "imported" });
    vi.spyOn(api.events, "feedback").mockResolvedValue({
      can_give: false,
      closes_at: "2025-03-18T15:00:00Z",
      rating: null,
      comment: "",
    });
    vi.spyOn(api.involvement, "get").mockResolvedValue({
      memberships: [],
      registrations: [],
      attendances: [
        {
          is_voided: false,
          source: "imported",
          registration: { event: ENDED_EVENT },
        } as Attendance,
      ],
    });
    openEventPage();

    expect(await screen.findByText(/4 March.* · Imported$/)).toBeVisible();
    expect(await screen.findByText("Attendance imported")).toBeVisible();
    expect(screen.queryByText("Checked in")).toBeNull();
  });
});

describe("EventDetailView feedback form", () => {
  /** Opens the event page for a student whose check-in was voided. */
  function openWithVoidedCheckIn(
    feedback: Partial<EventFeedbackState>,
    { isHidden = false }: { isHidden?: boolean } = {},
  ): void {
    vi.spyOn(api.auth, "getMe").mockResolvedValue({ is_staff: false } as UserMe);
    const detail = vi.spyOn(api.events, "getDetail");
    if (isHidden) detail.mockRejectedValue(new ApiError(404, "Not found."));
    else detail.mockResolvedValue(ENDED_EVENT);
    vi.spyOn(api.involvement, "get").mockResolvedValue({
      memberships: [],
      registrations: [],
      attendances: [{ is_voided: true, registration: { event: ENDED_EVENT } } as Attendance],
    });
    vi.spyOn(api.events, "feedback").mockResolvedValue({
      can_give: false,
      closes_at: "2025-03-18T15:00:00Z",
      rating: null,
      comment: "",
      ...feedback,
    });
    openEventPage();
  }

  it("asks for a rating when the server still accepts one after the check-in was voided", async () => {
    openWithVoidedCheckIn({ can_give: true });

    expect(await screen.findByRole("heading", { name: "How was it?" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Send feedback" })).toBeVisible();
    expect(
      screen.getByText(
        "Club officers don't see your name, but they may be able to work out which answer is yours. Campus staff can see who sent it.",
      ),
    ).toBeVisible();
  });

  it("asks for nothing when the server does not accept a rating", async () => {
    openWithVoidedCheckIn({ can_give: false });

    expect(await screen.findByRole("heading", { name: "Rover lab" })).toBeVisible();
    await vi.waitFor(() => expect(api.events.feedback).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "How was it?" })).toBeNull();
  });

  it("still asks for a rating when the event page is no longer open to the student", async () => {
    openWithVoidedCheckIn({ can_give: true }, { isHidden: true });

    expect(await screen.findByRole("heading", { level: 1, name: "Rover lab" })).toBeVisible();
    expect(screen.getByText(/This event's page is no longer open to you\./)).toBeVisible();
    expect(screen.getByRole("button", { name: "Send feedback" })).toBeVisible();
    expect(screen.queryByText("Lab 101")).toBeNull();
  });

  it("finds no event when the page is hidden and there is nothing to rate", async () => {
    openWithVoidedCheckIn({ can_give: false }, { isHidden: true });

    expect(await screen.findByText("Event not found")).toBeVisible();
    expect(screen.queryByText("Rover lab")).toBeNull();
  });
});

describe("EventDetailView feedback results", () => {
  /** Opens the event page for an officer of the hosting club. */
  function openAsOfficer(endsAt: string): void {
    vi.spyOn(api.auth, "getMe").mockResolvedValue({ is_staff: false } as UserMe);
    vi.spyOn(api.events, "getDetail").mockResolvedValue({
      ...ENDED_EVENT,
      ends_at: endsAt,
      can_manage: true,
    });
    vi.spyOn(api.involvement, "get").mockResolvedValue({
      memberships: [],
      registrations: [],
      attendances: [],
    });
    vi.spyOn(api.events, "feedbackSummary").mockResolvedValue({
      response_count: 5,
      minimum_shown: 5,
      average: 4.2,
      distribution: { "1": 0, "2": 0, "3": 1, "4": 2, "5": 2 },
      comments: ["Great talk"],
    });
    openEventPage();
  }

  it("shows an officer the results of an event that has just ended", async () => {
    openAsOfficer(new Date(Date.now() - 1000).toISOString());

    expect(await screen.findByText("Average 4.2 out of 5 from 5 responses")).toBeVisible();
    expect(screen.getByText("Great talk")).toBeVisible();
  });

  it("asks for no results while the event has not ended", async () => {
    openAsOfficer(new Date(Date.now() + 3_600_000).toISOString());

    expect(await screen.findByRole("heading", { name: "Rover lab" })).toBeVisible();
    expect(api.events.feedbackSummary).not.toHaveBeenCalled();
    expect(screen.queryByRole("region", { name: "Feedback" })).toBeNull();
  });
});
