/**
 * The page a phone opens after scanning the officer's screen, at `/events/:id/check-in?code=`.
 * Signed-in students confirm with one tap. The code is never sent on page load, so a link that
 * was opened by mistake cannot check anyone in.
 */

import { CheckCircle2 } from "lucide-react";
import type React from "react";
import { useId } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useCheckInEvent, useEvent } from "../../hooks/useEvents";
import { ApiError } from "../../lib/api";
import { CHECKIN_CODE_REFUSED_COPY, normaliseCheckInCode } from "../../lib/checkinCode";
import { formatClockTime, formatEventTimeRange } from "../../lib/eventTime";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Skeleton } from "../common/Skeleton";

const GENERIC_FAILURE = "That did not go through. Try again.";

/**
 * Turns a failed check-in into one plain sentence. Server refusals are already written for
 * people, so their text is shown as it is.
 *
 * @param error - The mutation error.
 * @returns The sentence to show.
 */
function checkInErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.message) return error.message;
  return GENERIC_FAILURE;
}

/**
 * Check-in landing page for a room code.
 *
 * @returns The confirm screen, the success state, or a plain explanation when no code came with
 *   the link.
 */
export const StudentCheckIn: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const contextId = useCourseContext() ?? undefined;
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const titleId = useId();
  const rawCode = searchParams.get("code");
  const code = normaliseCheckInCode(rawCode);
  const { data: event, isPending, isError: eventMissing } = useEvent(id, contextId);
  const checkIn = useCheckInEvent();

  const eventPath = `${contextId ? `/c/${contextId}` : ""}/events/${id ?? ""}`;

  if (isPending && !eventMissing) {
    return <Skeleton className="mx-auto h-64 w-full max-w-md" />;
  }

  if (eventMissing || !event) {
    return (
      <section aria-labelledby={titleId} className="mx-auto max-w-md space-y-4">
        <h1 id={titleId} className="text-title text-text">
          Check in
        </h1>
        <Alert variant="danger">We could not find this event. Check the link and try again.</Alert>
        <Link to="/events" className="text-link underline-offset-4 hover:underline">
          Browse events
        </Link>
      </section>
    );
  }

  if (checkIn.isSuccess) {
    return (
      <section
        aria-labelledby={titleId}
        role="status"
        className="mx-auto flex max-w-md flex-col items-center gap-4 text-center"
      >
        <CheckCircle2 className="size-12 text-success-text" aria-hidden="true" />
        <div>
          <h1 id={titleId} className="text-title text-text">
            You're checked in.
          </h1>
          <p className="mt-1 text-body text-text">{event.title}</p>
          <p className="text-small text-muted">
            Checked in at {formatClockTime(checkIn.data.checked_in_at, event.timezone)}
          </p>
        </div>
        <Button type="button" onClick={() => navigate(eventPath)} className="w-full">
          Back to event
        </Button>
      </section>
    );
  }

  const isMalformedCode = Boolean(rawCode) && !code;

  return (
    <section aria-labelledby={titleId} className="mx-auto max-w-md space-y-5">
      <div>
        <h1 id={titleId} className="text-title text-text">
          {event.title}
        </h1>
        <p className="text-body text-muted">
          {formatEventTimeRange(event.starts_at, event.ends_at, event.timezone)}
        </p>
      </div>

      {!code && !isMalformedCode && (
        <div className="space-y-4">
          <p className="text-body text-text">
            Scan the code on the event screen to check in. If you cannot scan it, ask the event
            officer for the PIN.
          </p>
          <Button variant="outline" onClick={() => navigate(eventPath)} className="w-full">
            Go to event
          </Button>
        </div>
      )}

      {isMalformedCode && <Alert variant="danger">{CHECKIN_CODE_REFUSED_COPY}</Alert>}

      {code && (
        <div className="space-y-4">
          <p className="text-body text-text">Confirm to check in to this event.</p>
          {checkIn.isError && <Alert variant="danger">{checkInErrorMessage(checkIn.error)}</Alert>}
          <Button
            size="lg"
            isLoading={checkIn.isPending}
            onClick={() => checkIn.mutate({ eventId: event.id, code })}
            className="w-full"
          >
            Check in
          </Button>
        </div>
      )}
    </section>
  );
};
