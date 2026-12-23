import {
  Archive,
  CalendarCheck,
  Check,
  CircleX,
  Clock,
  History,
  Hourglass,
  ListOrdered,
  Pencil,
  Users,
} from "lucide-react";
import type React from "react";
import { cn } from "../../lib/utils";
import type { CampusEvent, Organization, RecordSource } from "../../types";

/**
 * Status vocabulary. Every entry maps to a state the
 * service really has, so none are invented:
 *
 * - `request_pending`, `member`: `Membership.State` pending and active.
 * - `going`: `Registration.Status` registered.
 * - `waitlist`: `Registration.Status` waitlisted or offered, or a full event with a waitlist.
 * - `checked_in`: an `Attendance` record exists (`checked_in_at`).
 * - `attendance_imported`: an `Attendance` record from another system, which Engage did not verify.
 * - `full`: derived from `capacity` and `spots_left`.
 * - `cancelled`, `draft`: `Event.Status`.
 * - `ended`: derived from `ends_at` (the events feed already has a Past tab).
 * - `archived`: `Organization.Status`.
 */
export type StatusKind =
  | "request_pending"
  | "member"
  | "going"
  | "waitlist"
  | "checked_in"
  | "attendance_imported"
  | "full"
  | "cancelled"
  | "ended"
  | "draft"
  | "inactive"
  | "archived";

type Tone = "neutral" | "info" | "success" | "warning" | "danger";

const TONES: Record<Tone, string> = {
  neutral: "bg-neutral-bg text-neutral-text border-border",
  info: "bg-info-bg text-info-text border-info/30",
  success: "bg-success-bg text-success-text border-success/30",
  warning: "bg-warning-bg text-warning-text border-warning/30",
  danger: "bg-danger-bg text-danger-text border-danger/30",
};

const STATUSES: Record<StatusKind, { label: string; tone: Tone; Icon: typeof Check }> = {
  request_pending: { label: "Request pending", tone: "warning", Icon: Clock },
  member: { label: "Member", tone: "neutral", Icon: Check },
  going: { label: "You're going", tone: "info", Icon: CalendarCheck },
  waitlist: { label: "Waitlist", tone: "neutral", Icon: ListOrdered },
  checked_in: { label: "Checked in", tone: "success", Icon: Check },
  attendance_imported: { label: "Attendance imported", tone: "neutral", Icon: History },
  full: { label: "Full", tone: "neutral", Icon: Users },
  cancelled: { label: "Cancelled", tone: "danger", Icon: CircleX },
  ended: { label: "Ended", tone: "neutral", Icon: Hourglass },
  draft: { label: "Draft", tone: "neutral", Icon: Pencil },
  inactive: { label: "Inactive", tone: "warning", Icon: Hourglass },
  archived: { label: "Archived", tone: "danger", Icon: Archive },
};

/** Props for {@link StatusBadge}. */
export interface StatusBadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  /** Which state to show; the label, icon and tint come from the vocabulary. */
  status: StatusKind;
}

/**
 * State label that never relies on colour alone: an icon, the status text and a semantic tint.
 *
 * @param props - The status to show plus span attributes.
 * @returns A 4px-radius badge with icon and text.
 */
export const StatusBadge: React.FC<StatusBadgeProps> = ({ status, className, ...props }) => {
  const { label, tone, Icon } = STATUSES[status];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-badge border px-2 py-0.5 text-small font-medium",
        TONES[tone],
        className,
      )}
      {...props}
    >
      <Icon className="size-4 shrink-0" aria-hidden="true" />
      {label}
    </span>
  );
};

/**
 * Status for an attendance that was not voided.
 *
 * @param source - Where the attendance was recorded.
 * @returns `checked_in`, or `attendance_imported` for one that Engage did not verify.
 */
export function attendanceStatusKind(source: RecordSource): StatusKind {
  return source === "imported" ? "attendance_imported" : "checked_in";
}

/**
 * Maps a membership state from the API to a status, or null when nothing should show.
 *
 * @param membershipStatus - `Organization.membership_status` (pending, active, left, ...).
 * @returns `request_pending` for pending, `member` for active, otherwise null.
 */
export function membershipStatusKind(
  membershipStatus: string | null | undefined,
): StatusKind | null {
  if (membershipStatus === "pending") return "request_pending";
  if (membershipStatus === "active") return "member";
  return null;
}

/**
 * Derives the event-level status (not the viewer's RSVP) a list should show.
 *
 * @param event - Event fields used: `status`, `ends_at`, `capacity`, `spots_left`.
 * @param now - Clock to compare `ends_at` with; injectable for tests.
 * @returns cancelled, draft, ended or full when one applies, otherwise null.
 */
export function eventStatusKind(
  event: Pick<CampusEvent, "status" | "ends_at" | "capacity" | "spots_left">,
  now: Date = new Date(),
): StatusKind | null {
  if (event.status === "cancelled") return "cancelled";
  if (event.status === "draft") return "draft";
  if (new Date(event.ends_at) < now) return "ended";
  if (event.capacity !== null && event.spots_left === 0) return "full";
  return null;
}

/**
 * Status for an organization lifecycle.
 *
 * @param organization - Organization with a `status` field.
 * @returns `archived` for archived organizations, otherwise null.
 */
export function organizationStatusKind(
  organization: Pick<Organization, "status">,
): StatusKind | null {
  if (organization.status === "archived") return "archived";
  if (organization.status === "inactive") return "inactive";
  return null;
}
