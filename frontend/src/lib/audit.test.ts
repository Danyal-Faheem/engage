import { describe, expect, it } from "vitest";
import type { AuditEvent } from "../types";
import { formatAuditEvent } from "./audit";

function makeEvent(overrides: Partial<AuditEvent> = {}): AuditEvent {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    at: "2026-11-03T14:30:00Z",
    actor_name: "Sam",
    actor_kind: "user",
    action: "membership.removed",
    object_type: "organizations.membership",
    object_id: "00000000-0000-0000-0000-000000000002",
    changes: { display_name: "Alex Learner" },
    request_id: "req-1",
    ...overrides,
  };
}

describe("formatAuditEvent", () => {
  it("formats membership removal with member name and actor", () => {
    const formatted = formatAuditEvent(makeEvent());
    expect(formatted.summary).toBe("Membership removed (Alex Learner)");
    expect(formatted.actorLabel).toBe("Sam");
    expect(formatted.dateLabel).toMatch(/Nov/);
  });

  it("formats event status and PIN rotation without exposing secrets", () => {
    const published = formatAuditEvent(
      makeEvent({
        action: "event.status_changed",
        changes: { title: "Robotics Expo", status: ["draft", "published"] },
      }),
    );
    expect(published.summary).toBe("Event published (Robotics Expo)");

    const rotated = formatAuditEvent(
      makeEvent({
        action: "event.pin_rotated",
        changes: { title: "Robotics Expo", rotated: true },
      }),
    );
    expect(rotated.summary).toBe("Check-in PIN rotated (Robotics Expo)");
  });

  it("names a time change by its event", () => {
    const changed = formatAuditEvent(
      makeEvent({
        action: "event.schedule_changed",
        changes: {
          title: "Robotics Expo",
          ends_at: ["2026-11-03T18:00:00+00:00", "2026-11-03T20:00:00+00:00"],
        },
      }),
    );
    expect(changed.summary).toBe("Event time changed (Robotics Expo)");
  });

  it("says who an event was limited or opened to", () => {
    const summary = (audience: [string, string]) =>
      formatAuditEvent(
        makeEvent({
          action: "event.audience_changed",
          changes: { title: "Robotics Expo", audience },
        }),
      ).summary;
    expect(summary(["campus", "member"])).toBe("Event limited to members (Robotics Expo)");
    expect(summary(["member", "campus"])).toBe(
      "Event opened to everyone on campus (Robotics Expo)",
    );
  });

  it("names a join link change by its event, and never shows the link", () => {
    const changed = formatAuditEvent(
      makeEvent({
        action: "event.online_link_changed",
        changes: {
          title: "Robotics Expo",
          online_url: ["", "https://meet.example.org/expo"],
        },
      }),
    );
    expect(changed.summary).toBe("Join link changed (Robotics Expo)");
    expect(changed.summary).not.toContain("meet.example.org");
  });

  it("names repeating event changes in plain words", () => {
    expect(
      formatAuditEvent(
        makeEvent({
          action: "event_series.created",
          changes: { title: "Robotics", rrule: "FREQ=WEEKLY;BYDAY=TU;COUNT=4", occurrences: 4 },
        }),
      ).summary,
    ).toBe("Repeating event created (Robotics)");
    expect(
      formatAuditEvent(
        makeEvent({ action: "event_series.updated", changes: { scope: "all", fields: ["title"] } }),
      ).summary,
    ).toBe("Repeating event changed");
  });

  it("includes year when the event year differs from the current year", () => {
    const pastYear = new Date().getFullYear() - 2;
    const formatted = formatAuditEvent(makeEvent({ at: `${pastYear}-11-03T14:30:00Z` }));
    expect(formatted.dateLabel).toContain(String(pastYear));
  });

  it("formats role changes and falls back cleanly for unknown actions", () => {
    const roleChanged = formatAuditEvent(
      makeEvent({
        action: "membership.role_changed",
        changes: { display_name: "Taylor", role: ["member", "officer"] },
      }),
    );
    expect(roleChanged.summary).toBe("Role changed to officer (Taylor)");

    const unknown = formatAuditEvent(
      makeEvent({
        action: "custom.action_name",
        actor_name: "",
        changes: {},
      }),
    );
    expect(unknown.summary).toBe("Custom action name");
    expect(unknown.actorLabel).toBe("System");
  });
});
