import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../App";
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

const SPACE = {
  ...CLUB,
  slug: "intro-to-robotics",
  name: "Intro to Robotics",
  kind: "course_space",
  course: { id: "course-1", title: "Intro to Robotics", code: "ROBO101" },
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
  imported_history: { events: 0, attendances: 0 },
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

/** Answers requests for the viewer, the organization and its report. Every list is empty. */
function stubApi(organization: Organization, report: Partial<OrganizationReport> = {}): void {
  vi.stubGlobal("fetch", async (url: string) => {
    const { pathname } = new URL(url, "http://engage.test");
    if (pathname === `/api/v1/organizations/${organization.slug}/`) {
      return Response.json(organization);
    }
    if (pathname.startsWith("/api/v1/reports/")) return Response.json({ ...REPORT, ...report });
    if (pathname === "/api/v1/auth/me/") return Response.json({ id: "u1", is_staff: false });
    if (pathname === "/api/v1/events/") return Response.json({ results: [], next: null });
    return Response.json([]);
  });
}

/** Opens an organization's report page at its campus address. */
function openReport(organization: Organization): void {
  renderWithProviders(
    <Routes>
      <Route path="/clubs/:slug/reports" element={<ClubReportsPage />} />
    </Routes>,
    { route: `/clubs/${organization.slug}/reports` },
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("ClubReportsPage", () => {
  it("names the first column after the period that each row covers", async () => {
    stubApi(CLUB, { granularity: "week" });
    openReport(CLUB);

    const table = await screen.findByRole("table", { name: "Members by week" });

    expect(table).toHaveTextContent("Week starting");
    expect(table).not.toHaveTextContent("Day");
  });

  it("says that a club's counts are exact, small ones included", async () => {
    stubApi(CLUB);
    openReport(CLUB);

    expect(await screen.findByText(/Counts are exact/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("<5");
    // RSVPs, then check-ins.
    expect(await screen.findByRole("row", { name: /^Build night .* 3 2$/ })).toBeInTheDocument();
  });

  it("says who a course space's report counts, and does not call them all learners", async () => {
    stubApi(SPACE);
    openReport(SPACE);

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Course space report for Intro to Robotics",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Students who turned off .* are not counted, so figures can be lower/),
    ).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "People by day" })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/learners|club/i);
  });

  it("says in words what was imported, apart from the other numbers", async () => {
    stubApi(CLUB, { imported_history: { events: 1, attendances: 45 } });
    openReport(CLUB);

    expect(
      await screen.findByText(
        "This range also has 1 imported event and 45 imported attendance records from another system. The other numbers do not include them.",
      ),
    ).toBeInTheDocument();
  });

  it("does not mention imports when there are none", async () => {
    stubApi(CLUB);
    openReport(CLUB);

    expect(await screen.findByText("Events held")).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/import/i);
  });

  it("dates the count of people, because today's joiners are not in it yet", async () => {
    stubApi(SPACE);
    openReport(SPACE);

    expect(await screen.findByText("Counted to 5 Oct 2026")).toBeInTheDocument();
  });

  it("gives the count of people no date while the last day has no figures", async () => {
    const day = REPORT.series[0] as OrganizationReport["series"][number];
    const waiting = { ...day, start: "2026-10-06", available: false, active_members: null };
    stubApi(SPACE, { end: "2026-10-06", days_missing: 1, series: [day, waiting] });
    openReport(SPACE);

    expect(await screen.findByText("1 day in this range have no figures yet.")).toBeInTheDocument();
    expect(screen.queryByText(/Counted to/)).not.toBeInTheDocument();
  });

  it("explains who can see a course space's report to someone who cannot", async () => {
    stubApi({ ...SPACE, can_manage: false });
    openReport(SPACE);

    expect(
      await screen.findByText(
        "Only officers of this course space and campus staff can see its reports.",
      ),
    ).toBeInTheDocument();
  });

  it("stays in the course on the way to the report, back, and to the attendance table", async () => {
    stubApi(SPACE);
    const user = userEvent.setup();
    const space = "/c/context-1/clubs/intro-to-robotics";
    window.history.pushState({}, "", space);
    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Manage club" }));
    await user.click(screen.getByRole("menuitem", { name: "Reports" }));
    expect(window.location.pathname).toBe(`${space}/reports`);
    expect(await screen.findByRole("link", { name: "Back to Intro to Robotics" })).toHaveAttribute(
      "href",
      space,
    );

    await user.click(
      await screen.findByRole("link", { name: "See attendance for every event in this space" }),
    );
    expect(window.location.pathname).toBe(space);
    expect(await screen.findByRole("heading", { name: "Attendance" })).toBeInTheDocument();
  });
});
