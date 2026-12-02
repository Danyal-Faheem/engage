/**
 * Officer checklist on a club's Overview tab: what the club page still needs, with one action for
 * the club details and one for an event. Students never see it, and neither do course spaces and
 * inactive clubs. It also goes once the page is complete or the officer hides it.
 */

import { Circle, CircleCheck } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useEvents } from "../../hooks/useEvents";
import { type ClubChecklistItem, clubChecklist } from "../../lib/clubChecklist";
import type { Organization } from "../../types";
import { Button } from "../common/Button";

/** Props for {@link ClubSetupChecklist}. */
export interface ClubSetupChecklistProps {
  /** The club whose page is being checked. */
  organization: Organization;
  /** Opens the Edit club dialog, which the profile page owns. */
  onEdit: () => void;
}

/**
 * Storage key for the officer's choice to hide the checklist for one club.
 *
 * @param clubId - The club's id.
 * @returns The localStorage key.
 */
function hiddenKey(clubId: string): string {
  return `engage.club-checklist-hidden.${clubId}`;
}

/**
 * Reads whether the officer hid this club's checklist. Storage can be blocked, so a failure
 * reads as not hidden.
 *
 * @param clubId - The club's id.
 * @returns True when the checklist is hidden for this club.
 */
function readHidden(clubId: string): boolean {
  try {
    return window.localStorage.getItem(hiddenKey(clubId)) === "true";
  } catch {
    return false;
  }
}

/**
 * Remembers that the officer hid this club's checklist. A failed write only means the checklist
 * shows again on the next visit.
 *
 * @param clubId - The club's id.
 */
function writeHidden(clubId: string): void {
  try {
    window.localStorage.setItem(hiddenKey(clubId), "true");
  } catch {
    // Storage is unavailable, so the checklist stays visible until the club page is complete.
  }
}

/**
 * Renders the checklist for club managers. The events request runs only when the checklist could
 * show, so students and course spaces never trigger it.
 *
 * @param props - The club and the action that opens its edit dialog.
 * @returns The checklist section, or nothing when it does not apply.
 */
export const ClubSetupChecklist: React.FC<ClubSetupChecklistProps> = ({ organization, onEdit }) => {
  const showsForClub =
    organization.can_manage === true &&
    organization.kind === "club" &&
    organization.status === "active";
  if (!showsForClub) return null;
  return <ChecklistForClub key={organization.id} organization={organization} onEdit={onEdit} />;
};

/**
 * The checklist itself, for a club that the officer can manage. It waits for the upcoming-event
 * list before it shows, so the count never changes after the first paint.
 *
 * @param props - The club and the action that opens its edit dialog.
 * @returns The checklist section, or nothing when it is hidden or complete.
 */
const ChecklistForClub: React.FC<ClubSetupChecklistProps> = ({ organization, onEdit }) => {
  const [hidden, setHidden] = useState(() => readHidden(organization.id));
  const upcoming = useEvents({ organization: organization.id, tab: "upcoming" });
  if (upcoming.isPending) return null;

  const hasUpcomingEvent = (upcoming.data?.pages ?? []).some((page) =>
    page.results.some((event) => event.status === "published"),
  );
  const checklist = clubChecklist(organization, hasUpcomingEvent);
  if (hidden || checklist.done === checklist.total) return null;

  const needsDetails = checklist.items.some((item) => !item.done && item.action === "edit");
  const needsEvent = checklist.items.some((item) => !item.done && item.action === "create-event");

  return (
    <section
      aria-labelledby="club-checklist-heading"
      data-density="compact"
      className="space-y-3 rounded-control border border-border p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="club-checklist-heading" className="text-heading text-text">
            Get your club page ready
          </h2>
          <p className="text-small text-muted">
            {checklist.done} of {checklist.total} done
          </p>
        </div>
        <Button
          variant="tertiary"
          onClick={() => {
            writeHidden(organization.id);
            setHidden(true);
          }}
        >
          Hide
          <span className="sr-only"> the checklist</span>
        </Button>
      </div>

      <ul className="border-t border-border">
        {checklist.items.map((item) => (
          <ChecklistRow key={item.id} item={item} />
        ))}
      </ul>

      {(needsDetails || needsEvent) && (
        <div className="flex flex-wrap items-center gap-3">
          {needsDetails && (
            <Button variant="outline" onClick={onEdit}>
              Edit club
            </Button>
          )}
          {needsEvent && (
            <Link
              to={`/manage/events/new?organization=${organization.id}`}
              className="inline-flex min-h-11 items-center text-link hover:underline"
            >
              Create event
            </Link>
          )}
        </div>
      )}
    </section>
  );
};

/**
 * One checklist line. Its status is text as well as an icon, so it does not rely on colour.
 *
 * @param props - The item to show.
 * @returns A list item with the status icon, the instruction and the status text.
 */
const ChecklistRow: React.FC<{ item: ClubChecklistItem }> = ({ item }) => (
  <li className="flex min-h-(--row-height) flex-wrap items-center gap-x-2 border-b border-border py-2">
    {item.done ? (
      <CircleCheck aria-hidden="true" className="size-4 shrink-0 text-success-text" />
    ) : (
      <Circle aria-hidden="true" className="size-4 shrink-0 text-muted" />
    )}
    <span className="text-body text-text">{item.label}</span>
    <span className={item.done ? "text-small text-success-text" : "text-small text-muted"}>
      {item.done ? "Done" : "To do"}
    </span>
  </li>
);
