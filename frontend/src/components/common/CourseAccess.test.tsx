import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CourseContext } from "../../context/CourseContext";
import { nextCheckDelayMs } from "../../hooks/useCourseAccess";
import { renderWithProviders } from "../../test/render";
import type { CampusEvent, CourseAccess } from "../../types";
import { ClubProfileView } from "../clubs/ClubProfileView";
import { CourseContextHome } from "../clubs/CourseContextHome";
import { EventDetailView } from "../events/EventDetailView";

const EVENT = {
  id: "event-1",
  title: "Lab orientation",
  description: "",
  location: "",
  category: "workshop",
  status: "published",
  timezone: "UTC",
  starts_at: "2099-01-01T10:00:00Z",
  ends_at: "2099-01-01T11:00:00Z",
  capacity: null,
  active_registrations_count: 0,
  organization: { id: "space-1", slug: "intro-to-cs", name: "Intro to CS", kind: "course_space" },
} as unknown as CampusEvent;

const WAITING = "Adding you to this course";
const NOT_ADDED = "We could not add you to this course yet";

/** What the server knows. A test changes it to play the roster sync, a failure or a refusal. */
let server: { access: CourseAccess | null; eventStatus: number; sessionStatus: number };
let sessionRequests: number;

/** Sessions name the course space only once the student is in it, as the API does. */
function session() {
  const isIn = server.access === null;
  return {
    id: "u1",
    is_staff: false,
    contexts: [
      {
        id: "ctx-1",
        title: "Intro to CS",
        course_access: server.access,
        course_space: isIn ? { id: "space-1", slug: "intro-to-cs", name: "Intro to CS" } : null,
      },
    ],
  };
}

/** Lets the given time pass, with the requests and renders it causes. */
async function pass(ms: number): Promise<void> {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

/** Opens a page of the launched course and waits for its first answers. */
async function open(path: string): Promise<void> {
  renderWithProviders(
    <CourseContext.Provider value="ctx-1">
      <Routes>
        <Route path="/c/:contextId" element={<CourseContextHome />} />
        <Route path="/c/:contextId/events/:id" element={<EventDetailView />} />
        <Route path="/c/:contextId/clubs/:slug" element={<ClubProfileView />} />
      </Routes>
    </CourseContext.Provider>,
    { route: path },
  );
  await pass(100);
}

/** Records whether a text was on the page at any time, however short. */
function watchFor(text: string): () => boolean {
  let seen = false;
  const observer = new MutationObserver(() => {
    seen ||= document.body.textContent?.includes(text) ?? false;
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  return () => seen;
}

beforeEach(() => {
  vi.useFakeTimers();
  server = { access: "waiting", eventStatus: 404, sessionStatus: 200 };
  sessionRequests = 0;
  // jsdom has no ResizeObserver, which the event page's sticky action bar uses.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  vi.stubGlobal("fetch", async (url: string) => {
    const { pathname } = new URL(url, "http://engage.test");
    if (pathname === "/api/v1/auth/me/") {
      sessionRequests += 1;
      return Response.json(session(), { status: server.sessionStatus });
    }
    if (pathname === `/api/v1/events/${EVENT.id}/`) {
      const { eventStatus } = server;
      await new Promise((resolve) => setTimeout(resolve, 50));
      return Response.json(eventStatus === 200 ? EVENT : {}, { status: eventStatus });
    }
    if (pathname.startsWith("/api/v1/organizations/") && pathname !== "/api/v1/organizations/") {
      return Response.json({}, { status: 404 });
    }
    if (pathname.startsWith("/api/v1/me/involvement")) {
      return Response.json({ memberships: [], registrations: [], attendances: [] });
    }
    if (pathname.startsWith("/api/v1/me/")) return Response.json([]);
    return Response.json({ results: [], next: null });
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("CourseAccess", () => {
  it("opens the event by itself when the student is added, with no not-found in between", async () => {
    await open("/c/ctx-1/events/event-1");
    const sawNotFound = watchFor("Event not found");

    expect(screen.getByRole("heading", { level: 1, name: WAITING })).toBeInTheDocument();
    expect(screen.getByText(/less than a minute/)).toBeInTheDocument();

    server.access = null;
    server.eventStatus = 200;
    await pass(5_000);

    expect(screen.getByRole("heading", { level: 1, name: "Lab orientation" })).toBeInTheDocument();
    expect(sawNotFound()).toBe(false);

    const requests = sessionRequests;
    await pass(10 * 60_000);
    expect(sessionRequests).toBe(requests);
  });

  it("shows the usual not-found when the student is added and still may not see it", async () => {
    await open("/c/ctx-1/events/event-1");

    server.access = null;
    await pass(5_000);

    expect(screen.getByText("Event not found")).toBeInTheDocument();
    expect(screen.queryByText(WAITING)).not.toBeInTheDocument();
  });

  it("says what to do when the student is not added, stops asking, and can try again", async () => {
    await open("/c/ctx-1/events/event-1");
    server.access = "unavailable";
    await pass(5_000);

    expect(screen.getByRole("heading", { level: 1, name: NOT_ADDED })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to clubs" })).toHaveAttribute("href", "/c/ctx-1");
    const requests = sessionRequests;
    await pass(10 * 60_000);
    expect(sessionRequests).toBe(requests);

    server.access = null;
    server.eventStatus = 200;
    vi.useRealTimers();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Lab orientation" })).toBeVisible();
  });

  it("ends the wait when the checks keep failing", async () => {
    await open("/c/ctx-1/events/event-1");
    server.sessionStatus = 500;
    await pass(30_000);

    expect(screen.getByRole("heading", { level: 1, name: NOT_ADDED })).toBeInTheDocument();
    const requests = sessionRequests;
    await pass(10 * 60_000);
    expect(sessionRequests).toBe(requests);
  });

  it("never waits for a student who is in the course", async () => {
    server.access = null;
    await open("/c/ctx-1/events/event-1");

    expect(screen.getByText("Event not found")).toBeInTheDocument();
    await pass(10 * 60_000);
    expect(sessionRequests).toBe(1);
  });

  it("does not call a server error a wait", async () => {
    server.eventStatus = 500;
    await open("/c/ctx-1/events/event-1");

    expect(screen.queryByText(WAITING)).not.toBeInTheDocument();
  });

  it("stands in for a course space that is not open yet", async () => {
    await open("/c/ctx-1/clubs/space-1");

    expect(screen.getByRole("heading", { level: 1, name: WAITING })).toBeInTheDocument();
    expect(screen.queryByText("Club not found")).not.toBeInTheDocument();
  });

  it("explains the missing space on the course home, then gives way to it", async () => {
    await open("/c/ctx-1");
    expect(screen.getByRole("heading", { level: 2, name: WAITING })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Clubs" })).toBeInTheDocument();

    server.access = null;
    await pass(5_000);

    expect(screen.getByRole("region", { name: "Intro to CS" })).toBeInTheDocument();
    expect(screen.queryByText(WAITING)).not.toBeInTheDocument();
  });
});

describe("nextCheckDelayMs", () => {
  it("sends at most five checks in the first 45 seconds, and never one every second", () => {
    let elapsed = 0;
    let checks = 0;
    while (elapsed + nextCheckDelayMs(checks) <= 45_000) {
      elapsed += nextCheckDelayMs(checks);
      checks += 1;
    }

    expect(checks).toBeLessThanOrEqual(5);
    expect(nextCheckDelayMs(50)).toBe(15_000);
  });
});
