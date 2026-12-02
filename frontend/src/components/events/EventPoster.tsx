/**
 * Printable poster for one event. Its QR code opens the event page, where students RSVP. The sheet
 * never shows the check-in code, the room code, counts, attendee names or the online link.
 */

import { Printer } from "lucide-react";
import type React from "react";
import { Link, useParams } from "react-router-dom";
import { useEvent } from "../../hooks/useEvents";
import { useNow } from "../../hooks/useNow";
import { formatEventDayHeading, formatEventTimeRange } from "../../lib/eventTime";
import { eventToneKey } from "../../lib/tone";
import { Alert } from "../common/Alert";
import { Button, buttonClasses } from "../common/Button";
import { CoverImage } from "../common/CoverImage";
import { EmptyState } from "../common/EmptyState";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { Breadcrumbs } from "../shell/Breadcrumbs";
import { eventCategoryIcon } from "./categoryIcon";
import { QrCode } from "./QrCode";

/**
 * The poster page: controls above the sheet (hidden when printed), then a portrait sheet with the
 * event's picture, club, title, time, place and a QR code to the event page. Drafts and cancelled
 * events show a warning above the sheet, because the poster should not go up for them.
 *
 * @returns The poster for the event named in the URL.
 */
export const EventPoster: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const { data: event, isLoading, isError } = useEvent(id);
  const now = useNow();

  if (isLoading) {
    return (
      <div role="status" aria-busy="true" className="mx-auto max-w-[680px] space-y-4">
        <span className="sr-only">Loading poster</span>
        <Skeleton className="h-6 w-40" />
        <Skeleton className="aspect-video w-full" />
        <Skeleton className="h-8 w-2/3" />
        <Skeleton className="h-5 w-1/2" />
      </div>
    );
  }

  if (isError || !event) {
    return (
      <div className="mx-auto max-w-md pt-12">
        <EmptyState
          title="Event not found"
          description="This event does not exist, or it was removed."
          action={
            <Link to="/events" className={buttonClasses("primary")}>
              Back to events
            </Link>
          }
        />
      </div>
    );
  }

  const eventPath = `/events/${event.id}`;
  const pageUrl = `${window.location.origin}${eventPath}`;
  const clubName = event.organization.name;

  return (
    <div className="space-y-6">
      <div className="print:hidden space-y-4">
        <Breadcrumbs
          items={[
            { label: "Events", to: "/events" },
            { label: event.title, to: eventPath },
            { label: "Poster" },
          ]}
        />
        {event.status === "draft" && (
          <Alert variant="warning">
            This event is a draft. Publish it before you put up posters.
          </Alert>
        )}
        {event.status === "cancelled" && (
          <Alert variant="danger">This event is cancelled. Don't put up posters for it.</Alert>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" onClick={() => window.print()}>
            <Printer className="size-4" aria-hidden="true" />
            <span>Print poster</span>
          </Button>
          <Link to={eventPath} className={buttonClasses("tertiary")}>
            Back to event
          </Link>
        </div>
      </div>

      <article
        aria-label="Event poster"
        className="mx-auto max-w-[680px] space-y-6 rounded-card border border-border bg-surface p-6 print:border-0 print:shadow-none"
      >
        <CoverImage
          src={event.cover_url}
          alt=""
          toneKey={eventToneKey(event)}
          icon={eventCategoryIcon(event.category)}
          loading="eager"
          className="aspect-video w-full rounded-control border border-border"
        />

        <div className="flex items-center gap-3">
          <OrganizationLogo
            name={clubName}
            logoUrl={event.organization.logo_url}
            decorative
            className="size-10 shrink-0 rounded-badge"
            textClassName="text-body"
          />
          <p className="text-subheading text-text">{clubName}</p>
        </div>

        <div className="space-y-2">
          <h1 className="text-title text-text">{event.title}</h1>
          <p className="text-subheading text-text">
            {formatEventDayHeading(event.starts_at, event.timezone, now)}
          </p>
          <p className="text-body text-text">
            {formatEventTimeRange(event.starts_at, event.ends_at, event.timezone)}
          </p>
          {event.location && <p className="text-body text-text">{event.location}</p>}
          {event.audience === "member" && (
            <p className="text-body text-muted">For members of {clubName}</p>
          )}
        </div>

        <div className="flex flex-col items-start gap-4 border-t border-border pt-6 sm:flex-row sm:items-center">
          <QrCode value={pageUrl} label="Link to the event page" className="w-52 shrink-0" />
          <div className="min-w-0 space-y-2">
            <p className="text-body text-text">Scan to see details and RSVP</p>
            <p className="break-all text-small text-text">{pageUrl}</p>
          </div>
        </div>
      </article>
    </div>
  );
};
