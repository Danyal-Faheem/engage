/**
 * Plain-language formatters for organization audit log entries.
 */

import type { AuditEvent } from "../types";

/** Formatted display fields for a single audit log row. */
export interface FormattedAuditEvent {
  /** Primary plain-language description of what happened. */
  summary: string;
  /** Actor display label (e.g. "Sam", "System"). */
  actorLabel: string;
  /** Compact formatted date label (e.g. "3 Nov"). */
  dateLabel: string;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function stringField(record: Record<string, unknown>, key: string): string {
  const val = record[key];
  return typeof val === "string" ? val.trim() : "";
}

function transitionTarget(record: Record<string, unknown>, key: string): string {
  const val = record[key];
  if (Array.isArray(val) && val.length >= 2 && typeof val[1] === "string") {
    return val[1].trim();
  }
  return "";
}

/**
 * Formats an {@link AuditEvent} into concise plain-language strings for the officer activity list.
 *
 * @param event - Audit event returned by the backend API.
 * @returns Plain-language summary, actor label, and short date label.
 */
export function formatAuditEvent(event: AuditEvent): FormattedAuditEvent {
  const changes = asRecord(event.changes);
  const memberName = stringField(changes, "display_name");
  const eventTitle = stringField(changes, "event_title") || stringField(changes, "title");

  let summary: string;
  switch (event.action) {
    case "announcement.posted":
      summary = "Update posted";
      break;
    case "announcement.edited":
      summary = "Update edited";
      break;
    case "announcement.removed":
      summary = "Update removed";
      break;
    case "membership.approved":
      summary = memberName ? `Membership approved (${memberName})` : "Membership approved";
      break;
    case "membership.declined":
      summary = memberName ? `Membership declined (${memberName})` : "Membership declined";
      break;
    case "membership.removed":
      summary = memberName ? `Membership removed (${memberName})` : "Membership removed";
      break;
    case "membership.restored":
      summary = memberName ? `Membership restored (${memberName})` : "Membership restored";
      break;
    case "membership.left":
      summary = memberName ? `Member left (${memberName})` : "Member left";
      break;
    case "membership.role_changed": {
      const nextRole = transitionTarget(changes, "role");
      const roleLabel = nextRole ? `Role changed to ${nextRole}` : "Role changed";
      summary = memberName ? `${roleLabel} (${memberName})` : roleLabel;
      break;
    }
    case "event.status_changed": {
      const nextStatus = transitionTarget(changes, "status");
      const base =
        nextStatus === "published"
          ? "Event published"
          : nextStatus === "cancelled"
            ? "Event cancelled"
            : "Event status changed";
      summary = eventTitle ? `${base} (${eventTitle})` : base;
      break;
    }
    case "event.schedule_changed":
      summary = eventTitle ? `Event time changed (${eventTitle})` : "Event time changed";
      break;
    case "event.audience_changed": {
      const base =
        transitionTarget(changes, "audience") === "member"
          ? "Event limited to members"
          : "Event opened to everyone on campus";
      summary = eventTitle ? `${base} (${eventTitle})` : base;
      break;
    }
    case "event.online_link_changed":
      summary = eventTitle ? `Join link changed (${eventTitle})` : "Join link changed";
      break;
    case "event.pin_rotated":
      summary = eventTitle ? `Check-in PIN rotated (${eventTitle})` : "Check-in PIN rotated";
      break;
    case "event_series.created":
      summary = eventTitle ? `Repeating event created (${eventTitle})` : "Repeating event created";
      break;
    case "event_series.published":
      summary = eventTitle
        ? `Repeating event published (${eventTitle})`
        : "Repeating event published";
      break;
    case "event_series.updated":
      summary = "Repeating event changed";
      break;
    case "event_series.cancelled":
      summary = eventTitle
        ? `Repeating event cancelled (${eventTitle})`
        : "Repeating event cancelled";
      break;
    case "attendance.voided":
      summary = memberName
        ? `Attendance voided (${memberName})`
        : eventTitle
          ? `Attendance voided (${eventTitle})`
          : "Attendance voided";
      break;
    case "attendance.restored":
      summary = memberName
        ? `Attendance restored (${memberName})`
        : eventTitle
          ? `Attendance restored (${eventTitle})`
          : "Attendance restored";
      break;
    case "attendance.exported":
      summary = eventTitle ? `Attendance exported (${eventTitle})` : "Attendance exported";
      break;
    default: {
      const words = event.action.replace(/[._]/g, " ").trim();
      summary = words ? words.charAt(0).toUpperCase() + words.slice(1) : "Activity recorded";
      break;
    }
  }

  const parsedDate = new Date(event.at);
  let dateLabel = "";
  if (!Number.isNaN(parsedDate.getTime())) {
    const includeYear = parsedDate.getFullYear() !== new Date().getFullYear();
    dateLabel = new Intl.DateTimeFormat(
      undefined,
      includeYear
        ? { day: "numeric", month: "short", year: "numeric" }
        : { day: "numeric", month: "short" },
    ).format(parsedDate);
  }

  return {
    summary,
    actorLabel: event.actor_name || "System",
    dateLabel,
  };
}
