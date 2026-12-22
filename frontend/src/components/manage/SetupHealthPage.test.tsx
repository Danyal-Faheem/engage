import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CHECK_POLL_MS } from "../../hooks/useSetupHealth";
import { renderWithProviders } from "../../test/render";
import type { SetupCheck, SetupChecklistItem, SetupHealth, SetupNetworkRun } from "../../types";
import { SetupHealthPage } from "./SetupHealthPage";

const DOCS = "https://docs.example.edu/operations.md";
const NOW = "2026-10-05T10:30:00Z";

/** A finding, "OK" unless a test says otherwise. */
function finding(message: string, level: SetupCheck["level"] = "ok"): SetupCheck {
  return { check: "database", title: "Database", level, message, doc_url: `${DOCS}#database` };
}

/** A checklist item that Engage found to be done, unless a test says otherwise. */
function item(key: string, extra: Partial<SetupChecklistItem> = {}): SetupChecklistItem {
  return {
    key,
    title: key,
    todo: `Set up ${key}.`,
    state: "done",
    manual: false,
    doc_url: `${DOCS}#${key}`,
    acknowledged_by: null,
    acknowledged_at: null,
    note: "",
    ...extra,
  };
}

/** A connection check, finished unless a test says otherwise. */
function run(extra: Partial<SetupNetworkRun> = {}): SetupNetworkRun {
  return { state: "finished", created_at: NOW, finished_at: NOW, results: [], ...extra };
}

/** What the server answers next, and the requests that the page sent. */
let health: SetupHealth;
let requests: { method: string; path: string; body: unknown }[] = [];
let refusal: { status: number; body: unknown } | null = null;

/** Answers the page's requests. Writes answer with nothing, or with `refusal`. */
function stubApi(): void {
  vi.stubGlobal("fetch", async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    if (path === "/api/v1/auth/me/") {
      return Response.json({ id: "u1", email: "staff@example.edu", is_staff: true });
    }
    requests.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : null });
    if (refusal && (method !== "GET" || refusal.status >= 500)) {
      return Response.json(refusal.body, { status: refusal.status });
    }
    if (method === "GET") return Response.json(health);
    if (path.endsWith("/network-checks/")) return Response.json(run(), { status: 202 });
    return new Response(null, { status: 204 });
  });
}

/** The list items of the section with this heading. */
async function rowsOf(heading: string): Promise<HTMLElement[]> {
  const section = await screen.findByRole("region", { name: heading });
  return within(section).queryAllByRole("listitem");
}

/** The requests that change something. */
function writes() {
  return requests.filter((request) => request.method !== "GET");
}

describe("SetupHealthPage", () => {
  beforeEach(() => {
    requests = [];
    refusal = null;
    health = {
      generated_at: NOW,
      checks: [finding("Connected.")],
      checklist: [item("Sign-in")],
      latest_network_run: null,
    };
    stubApi();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("lists failures before warnings, with a link to the fix, and the rest apart", async () => {
    health.checks = [
      finding("Slow.", "warn"),
      finding("Fine."),
      finding("Uses UTC.", "info"),
      finding("Down.", "fail"),
    ];
    health.latest_network_run = run({
      results: [finding("No answer.", "warn"), finding("Down.", "fail")],
    });

    renderWithProviders(<SetupHealthPage />);

    const attention = await rowsOf("Needs attention");
    expect(attention.map((row) => row.querySelector("p + p")?.textContent)).toEqual([
      "Down.",
      "Slow.",
      "No answer.",
    ]);
    expect(attention[0]).toHaveTextContent("Problem");
    expect(attention[1]).toHaveTextContent("Warning");
    expect(within(attention[0] as HTMLElement).getByRole("link")).toHaveAccessibleName(
      "How to fix: Database (opens in a new tab)",
    );
    const fine = await rowsOf("Passed checks and notes");
    expect(fine.map((row) => row.querySelector("p + p")?.textContent)).toEqual([
      "Uses UTC.",
      "Fine.",
    ]);
    expect(within(fine[0] as HTMLElement).queryByRole("link")).toBeNull();
  });

  it("puts problems first and the checklist after them until every item is done", async () => {
    health.checklist = [item("Sign-in"), item("Worker", { state: "unknown" })];
    const { unmount } = renderWithProviders(<SetupHealthPage />);

    const rows = await rowsOf("First-run checklist");
    expect(rows[0]).toHaveTextContent("Could not check");
    expect(screen.getByText("1 of 2 done")).toBeInTheDocument();
    expect(rows[1]).toHaveTextContent("Set up");
    const headings = screen.getAllByRole("heading", { level: 2 });
    expect(headings[0]).toHaveTextContent("Needs attention");
    expect(headings[1]).toHaveTextContent("First-run");
    unmount();

    health.checklist = [item("Sign-in"), item("Worker")];
    renderWithProviders(<SetupHealthPage />);

    await screen.findByText("2 of 2 done");
    expect(screen.getAllByRole("heading", { level: 2 }).at(-1)).toHaveTextContent("First-run");
  });

  it("does not call untested connections fine", async () => {
    const { unmount } = renderWithProviders(<SetupHealthPage />);
    expect(await screen.findByText(/connections to your LMS are not tested yet/)).toBeVisible();
    unmount();

    health.latest_network_run = run({ results: [finding("The LMS can be reached.")] });
    renderWithProviders(<SetupHealthPage />);
    expect(await screen.findByText("Engage found no problems.")).toBeVisible();
  });

  it("marks a manual item as done with a note, and takes it back", async () => {
    const user = userEvent.setup();
    health.checklist = [item("backups", { state: "todo", manual: true })];
    renderWithProviders(<SetupHealthPage />);

    await user.click(await screen.findByRole("button", { name: "Mark as done: backups" }));
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByRole("textbox"), "  Nightly ");
    health.checklist = [
      item("backups", {
        manual: true,
        acknowledged_by: "Sam",
        acknowledged_at: NOW,
        note: "Nightly",
      }),
    ];
    await user.click(within(dialog).getByRole("button", { name: "Mark as done" }));

    expect(await screen.findByText(/Marked by Sam on .*\. Nightly/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Undo: backups" }));

    await waitFor(() =>
      expect(writes()).toEqual([
        {
          method: "POST",
          path: "/api/v1/staff/setup/acknowledge/",
          body: { key: "backups", note: "Nightly" },
        },
        { method: "DELETE", path: "/api/v1/staff/setup/acknowledge/backups/", body: null },
      ]),
    );
  });

  it("offers no button for an item that Engage finds out itself", async () => {
    health.checklist = [item("Sign-in", { state: "todo" }), item("Worker")];

    renderWithProviders(<SetupHealthPage />);

    for (const row of await rowsOf("First-run checklist")) {
      expect(within(row).queryByRole("button")).toBeNull();
    }
  });

  it.each(["todo", "done"] as const)(
    "sends a test email while the item is %s, and says what to do when it does not arrive",
    async (state) => {
      const user = userEvent.setup();
      health.checklist = [item("email", { state })];
      renderWithProviders(<SetupHealthPage />);

      await user.click(await screen.findByRole("button", { name: "Send a test email" }));

      expect(await screen.findByText(/on its way\. If it does not arrive/)).toBeInTheDocument();
      expect(writes()).toEqual([
        { method: "POST", path: "/api/v1/staff/setup/test-email/", body: null },
      ]);
    },
  );

  it("shows why the server refused a connection check", async () => {
    const user = userEvent.setup();
    renderWithProviders(<SetupHealthPage />);
    refusal = { status: 429, body: { detail: "Too many attempts. Try again in 4 minutes." } };

    await user.click(await screen.findByRole("button", { name: "Check connections" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 4 minutes.");
  });

  it("asks again while a connection check runs, and stops once it is finished", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    health.latest_network_run = run({ state: "waiting", finished_at: null });
    renderWithProviders(<SetupHealthPage />);
    expect(await screen.findByText(/^Checking\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check connections" })).toBeDisabled();

    health.latest_network_run = run({ results: [finding("The LMS can be reached.")] });
    await act(() => vi.advanceTimersByTimeAsync(CHECK_POLL_MS));

    expect(await screen.findByText("The LMS can be reached.")).toBeInTheDocument();
    expect(screen.getByText(/^Last checked/)).toBeInTheDocument();
    const sent = requests.length;
    await act(() => vi.advanceTimersByTimeAsync(5 * CHECK_POLL_MS));
    expect(requests).toHaveLength(sent);
  });

  it("stops asking after five minutes and points to the background worker", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    health.generated_at = "2026-10-05T10:35:00Z";
    health.latest_network_run = run({ state: "running", finished_at: null });

    renderWithProviders(<SetupHealthPage />);

    expect(await screen.findByText("The check has not finished")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check connections" })).toBeEnabled();
    const sent = requests.length;
    await act(() => vi.advanceTimersByTimeAsync(5 * CHECK_POLL_MS));
    expect(requests).toHaveLength(sent);
  });

  it("lets staff start again after a run from before a clock correction", async () => {
    health.latest_network_run = run({
      state: "waiting",
      created_at: "2026-10-06T10:30:00Z",
      finished_at: null,
    });

    renderWithProviders(<SetupHealthPage />);

    expect(await screen.findByRole("button", { name: "Check connections" })).toBeEnabled();
  });

  it("stops asking when the server fails during a connection check", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    health.latest_network_run = run({ state: "waiting", finished_at: null });
    renderWithProviders(<SetupHealthPage />);
    await screen.findByText(/^Checking\./);

    refusal = { status: 500, body: {} };
    await act(() => vi.advanceTimersByTimeAsync(CHECK_POLL_MS));

    expect(await screen.findByText("Setup health could not load")).toBeInTheDocument();
    const sent = requests.length;
    await act(() => vi.advanceTimersByTimeAsync(5 * CHECK_POLL_MS));
    expect(requests).toHaveLength(sent);
  });

  it("points to the command when the page cannot load", async () => {
    refusal = { status: 500, body: {} };

    renderWithProviders(<SetupHealthPage />);

    expect(await screen.findByRole("alert")).toHaveTextContent("run engage_doctor on the server");
  });
});
