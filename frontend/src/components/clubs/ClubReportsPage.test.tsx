import { screen } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "../../test/render";
import type { Organization, OrganizationReport } from "../../types";
import { ClubReportsPage } from "./ClubReportsPage";

const CLUB = {
  id: "org-1",
  slug: "robotics",
  name: "Robotics Society",
  kind: "club",
  can_manage: true,
} as Organization;

const REPORT: OrganizationReport = {
  organization: { id: "org-1", name: "Robotics Society", slug: "robotics", kind: "club" },
  start: "2026-10-05",
  end: "2026-10-05",
  granularity: "day",
  data_through: "2026-10-05",
  days_missing: 0,
  totals: {
    events_held: 1,
    rsvps: 3,
    attendances: 2,
    no_shows: 1,
    no_show_rate: 0.333,
    unique_attendees: 2,
    repeat_attendees: 0,
  },
  series: [
    {
      start: "2026-10-05",
      available: true,
      events_held: 1,
      rsvps: 3,
      attendances: 2,
      no_shows: 1,
      new_members: 4,
      active_members: 21,
    },
  ],
  events: [
    {
      event_id: "event-1",
      title: "Build night",
      starts_at: "2026-10-05T18:00:00Z",
      rsvps: 3,
      attendances: 2,
    },
  ],
};

/** Answers the page's requests: the viewer, the terms, the organization and its report. */
function stubApi(organization: Organization, report: Partial<OrganizationReport> = {}): void {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.startsWith("/api/v1/organizations/")) return Response.json(organization);
    if (url.startsWith("/api/v1/reports/")) return Response.json({ ...REPORT, ...report });
    return Response.json(url.startsWith("/api/v1/terms/") ? [] : { id: "u1", is_staff: false });
  });
}

/** Opens the report page at its campus address. */
function openReport(): void {
  renderWithProviders(
    <Routes>
      <Route path="/clubs/:slug/reports" element={<ClubReportsPage />} />
    </Routes>,
    { route: "/clubs/robotics/reports" },
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("ClubReportsPage", () => {
  it("names the first column after the period that each row covers", async () => {
    stubApi(CLUB, { granularity: "week" });
    openReport();

    const table = await screen.findByRole("table", { name: "Members by week" });

    expect(table).toHaveTextContent("Week starting");
    expect(table).not.toHaveTextContent("Day");
  });

  it("says that a club's counts are exact, small ones included", async () => {
    stubApi(CLUB);
    openReport();

    expect(await screen.findByText(/Counts are exact/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("<5");
    // RSVPs, then check-ins.
    expect(await screen.findByRole("row", { name: /^Build night .* 3 2$/ })).toBeInTheDocument();
  });
});
