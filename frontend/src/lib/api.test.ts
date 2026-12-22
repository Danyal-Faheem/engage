import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, fetchEventCalendarIcs, getCsrfToken } from "./api";

describe("getCsrfToken", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("returns null when document is undefined", () => {
    vi.stubGlobal("document", undefined);

    expect(getCsrfToken()).toBeNull();
  });

  it("reads the engage_csrftoken cookie including URL-encoded values", () => {
    vi.stubGlobal("document", {
      cookie: "engage_csrftoken=abc%2B123%3D%3D; theme=neutral",
    });

    expect(getCsrfToken()).toBe("abc+123==");
  });

  it("ignores a parent-domain csrftoken cookie when both cookies exist", () => {
    vi.stubGlobal("document", {
      cookie: "csrftoken=lms-parent-token; engage_csrftoken=engage-token-123",
    });
    expect(getCsrfToken()).toBe("engage-token-123");

    vi.stubGlobal("document", {
      cookie: "engage_csrftoken=engage-token-456; csrftoken=lms-parent-token",
    });
    expect(getCsrfToken()).toBe("engage-token-456");
  });

  it("returns null when only csrftoken or a similarly named cookie exists", () => {
    vi.stubGlobal("document", {
      cookie: "csrftoken=lms-parent-token; other_engage_csrftoken=wrong-token",
    });

    expect(getCsrfToken()).toBeNull();
  });

  it("returns null when engage_csrftoken is empty", () => {
    vi.stubGlobal("document", {
      cookie: "engage_csrftoken=",
    });

    expect(getCsrfToken()).toBeNull();
  });
});

describe("fetchEventCalendarIcs", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("downloads blob and filename for valid text/calendar responses", async () => {
    const icsBlob = new Blob(["BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"], {
      type: "text/calendar",
    });
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(icsBlob, {
        status: 200,
        headers: {
          "Content-Type": "text/calendar; charset=utf-8",
          "Content-Disposition": 'attachment; filename="event-abc.ics"',
        },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchEventCalendarIcs("abc");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/events/abc/calendar.ics", {
      credentials: "same-origin",
    });
    expect(result.filename).toBe("event-abc.ics");
    await expect(result.blob.text()).resolves.toContain("BEGIN:VCALENDAR");
  });

  it("throws ApiError on 403/404 without downloading a JSON error as .ics", async () => {
    for (const status of [403, 404]) {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(JSON.stringify({ detail: "Not found" }), {
            status,
            headers: { "Content-Type": "application/json" },
          }),
        ),
      );

      await expect(fetchEventCalendarIcs("missing")).rejects.toMatchObject({
        name: "ApiError",
        status,
        message: "This calendar file is not available right now.",
      });
    }
  });

  it("throws ApiError when a 200 response is not text/calendar", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("<html>login</html>", {
          status: 200,
          headers: { "Content-Type": "text/html" },
        }),
      ),
    );

    await expect(fetchEventCalendarIcs("abc")).rejects.toBeInstanceOf(ApiError);
  });
});

describe("api.events.rsvp", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends the answers as a JSON body when the event asks questions", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        new Response("{}", { status: 201, headers: { "Content-Type": "application/json" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await api.events.rsvp("evt-1", { q1: "Vegan", q2: true });

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/v1/events/evt-1/rsvp/");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ answers: { q1: "Vegan", q2: true } });
  });

  it("sends no body when there are no answers, as before", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        new Response("{}", { status: 201, headers: { "Content-Type": "application/json" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await api.events.rsvp("evt-1");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(init.body).toBeUndefined();
  });
});

describe("api.organizations.reactivate", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts to the staff reactivate route for the club", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await api.organizations.reactivate("chess-club");

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/v1/organizations/chess-club/reactivate/");
    expect(init.method).toBe("POST");
  });
});

describe("officer seats", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** Answers every request with an empty object and returns the mock, to read what was sent. */
  function stubFetch() {
    const fetchMock = vi
      .fn()
      .mockImplementation(
        async () =>
          new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }),
      );
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("appoints to a position with a term and an end date", async () => {
    const fetchMock = stubFetch();

    await api.organizations.appointOfficer("chess-club", "member-1", {
      positionId: "position-1",
      title: "",
      termId: "term-1",
      endsOn: "2027-05-31",
    });

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/v1/organizations/chess-club/appoint-officer/");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({
      membership_id: "member-1",
      position: "position-1",
      officer_title: "",
      term: "term-1",
      ends_on: "2027-05-31",
    });
  });

  it("sends a title only for a seat without a position, because the server refuses both", async () => {
    const fetchMock = stubFetch();
    const seat = { title: "Webmaster", termId: null, endsOn: null };

    await api.organizations.appointOfficer("chess-club", "member-1", { ...seat, positionId: null });
    await api.organizations.appointOfficer("chess-club", "member-1", { ...seat, positionId: "p1" });

    const titles = fetchMock.mock.calls.map(
      ([, init]) => JSON.parse(String((init as RequestInit).body)).officer_title,
    );
    expect(titles).toEqual(["Webmaster", ""]);
  });

  it("ends a seat by membership", async () => {
    const fetchMock = stubFetch();

    await api.organizations.endOfficerSeat("chess-club", "member-1");

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/v1/organizations/chess-club/remove-officer/");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ membership_id: "member-1" });
  });

  it("escapes the member search text", async () => {
    const fetchMock = stubFetch();

    await api.organizations.getMembers("chess-club", undefined, "sam+club@campus.edu");

    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      "/api/v1/organizations/chess-club/members/?search=sam%2Bclub%40campus.edu",
    );
  });
});
