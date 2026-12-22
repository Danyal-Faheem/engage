import { screen } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../lib/api";
import { renderWithProviders } from "../../test/render";
import type { CampusEvent, UserMe } from "../../types";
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
