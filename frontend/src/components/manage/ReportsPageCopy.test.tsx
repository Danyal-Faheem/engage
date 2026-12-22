import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "../../test/render";
import type { CampusReport } from "../../types";
import { ReportsPage } from "./ReportsPage";

const REPORT: CampusReport = {
  start: "2026-10-05",
  end: "2026-10-05",
  granularity: "day",
  data_through: "2026-10-05",
  days_missing: 0,
  totals: {
    events_held: 17,
    rsvps: 0,
    attendances: 0,
    no_shows: 0,
    no_show_rate: null,
    unique_attendees: 0,
    first_time_attendees: 0,
    new_members: 0,
    active_members: 0,
  },
  series: [],
  clubs_by_activity: [],
  events_by_category: [
    { category: "social", label: "Social", events: null, suppressed: true },
    { category: "workshop", label: "Workshop", events: null, suppressed: true },
  ],
};

afterEach(() => vi.unstubAllGlobals());

describe("ReportsPage", () => {
  it("says which counts are exact and which are hidden", async () => {
    vi.stubGlobal("fetch", async (url: string) =>
      Response.json(url.startsWith("/api/v1/reports/") ? REPORT : []),
    );
    renderWithProviders(<ReportsPage />);

    expect(screen.getByText(/Totals and daily figures are exact/)).toBeInTheDocument();
    expect(screen.getByText(/hide counts of 1 to 4/)).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Events by category" });
    expect(table).toHaveTextContent("SocialHiddenWorkshopHidden");
    // One of the two is a larger count, so nothing on the page may call it under 5.
    expect(document.body).not.toHaveTextContent("<5");
  });
});
