import { describe, expect, it } from "vitest";
import { eventStatusKind, membershipStatusKind, organizationStatusKind } from "./StatusBadge";

const NOW = new Date("2026-11-04T12:00:00Z");
const base = {
  status: "published" as const,
  ends_at: "2026-11-05T12:00:00Z",
  capacity: 10 as number | null,
  spots_left: 3 as number | null | undefined,
};

describe("membershipStatusKind", () => {
  it("maps only the states the service shows to learners", () => {
    expect(membershipStatusKind("pending")).toBe("request_pending");
    expect(membershipStatusKind("active")).toBe("member");
    expect(membershipStatusKind("left")).toBeNull();
    expect(membershipStatusKind(null)).toBeNull();
    expect(membershipStatusKind(undefined)).toBeNull();
  });
});

describe("eventStatusKind", () => {
  it("prefers cancelled and draft over time and capacity", () => {
    expect(eventStatusKind({ ...base, status: "cancelled", spots_left: 0 }, NOW)).toBe("cancelled");
    expect(eventStatusKind({ ...base, status: "draft" }, NOW)).toBe("draft");
  });

  it("reports ended once ends_at has passed", () => {
    expect(eventStatusKind({ ...base, ends_at: "2026-11-04T11:00:00Z" }, NOW)).toBe("ended");
  });

  it("reports full only for capped events with no spots left", () => {
    expect(eventStatusKind({ ...base, spots_left: 0 }, NOW)).toBe("full");
    expect(eventStatusKind({ ...base, capacity: null, spots_left: null }, NOW)).toBeNull();
    expect(eventStatusKind(base, NOW)).toBeNull();
  });
});

describe("organizationStatusKind", () => {
  it("marks archived organizations only", () => {
    expect(organizationStatusKind({ status: "archived" })).toBe("archived");
    expect(organizationStatusKind({ status: "active" })).toBeNull();
  });
});
