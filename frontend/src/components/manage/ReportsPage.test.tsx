import { screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "../../test/render";
import { ReportsPage } from "./ReportsPage";

const THEME = { preset: "neutral", primary: null, logoUrl: null, name: "Engage" };

/** Report requests sent so far, as their query strings. */
let reportQueries: string[] = [];

/** Puts a theme in the page, as the server does. */
function inlineTheme(theme: object): void {
  const script = document.createElement("script");
  script.id = "engage-theme";
  script.type = "application/json";
  script.textContent = JSON.stringify(theme);
  document.head.append(script);
}

/** Answers the page's requests: the theme, no terms, and a report that never arrives. */
function stubApi(theme: object): void {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/api/v1/reports/campus/")) {
      reportQueries.push(url.split("?")[1] ?? "");
      return new Promise(() => {});
    }
    return Promise.resolve(Response.json(url.startsWith("/api/v1/theme/") ? theme : []));
  });
}

describe("ReportsPage", () => {
  beforeEach(() => {
    reportQueries = [];
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-10-05T10:30:00Z") });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    document.getElementById("engage-theme")?.remove();
  });

  // The two campuses are never on the same day, so the browser's own day cannot pass both.
  it.each([
    ["Pacific/Kiritimati", "6 Sept 2026 to 5 Oct 2026", "from=2026-09-06&to=2026-10-05"],
    ["Pacific/Pago_Pago", "4 Sept 2026 to 3 Oct 2026", "from=2026-09-04&to=2026-10-03"],
  ])("asks for days that are complete on campus in %s", async (zone, shown, query) => {
    const theme = { ...THEME, campus_timezone: zone };
    inlineTheme(theme);
    stubApi(theme);

    renderWithProviders(<ReportsPage />);

    expect(screen.getByText(shown)).toBeInTheDocument();
    await waitFor(() => expect(reportQueries).toEqual([query]));
  });

  it("moves to the campus day when the theme arrives after the page", async () => {
    stubApi({ ...THEME, campus_timezone: "Pacific/Kiritimati" });

    renderWithProviders(<ReportsPage />);

    expect(await screen.findByText("6 Sept 2026 to 5 Oct 2026")).toBeInTheDocument();
  });
});
