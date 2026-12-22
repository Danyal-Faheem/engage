/**
 * Standalone Event Detail View for /events/:id and /c/:contextId/events/:id.
 *
 * Mobile: title, one fact line each for when, where, how many are going and the club, then the
 * details, with the single primary action in a sticky bottom bar. Desktop: details on the left
 * and an action card plus the officer tools on the right.
 */

import {
  Bookmark,
  BookmarkCheck,
  Calendar,
  CalendarClock,
  Link2,
  MapPin,
  Repeat,
  Users,
} from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import {
  useCancelRsvpEvent,
  useClaimOffer,
  useEvent,
  useRsvpEvent,
  useSetEventInterest,
} from "../../hooks/useEvents";
import { useInvolvement } from "../../hooks/useInvolvement";
import { useNow } from "../../hooks/useNow";
import { ApiError, apiFormErrors, fetchEventCalendarIcs, requestErrorMessage } from "../../lib/api";
import { saveBlob } from "../../lib/download";
import {
  attendanceSources,
  deriveEventRowState,
  type EventRowState,
  spotsLeftText,
} from "../../lib/eventList";
import type { RsvpAnswers } from "../../lib/eventQuestions";
import { hostedByLine } from "../../lib/eventReview";
import { formatClockTime, formatEventDayHeading, formatEventTimeRange } from "../../lib/eventTime";
import { eventCategoryLabel } from "../../lib/labels";
import { eventToneKey } from "../../lib/tone";
import { pluralize } from "../../lib/utils";
import {
  offerDeadlineText,
  type WaitlistAction,
  waitlistAction,
  waitlistPositionText,
} from "../../lib/waitlist";
import type { CampusEvent, EventQuestion } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { CourseAccess } from "../common/CourseAccess";
import { CoverImage } from "../common/CoverImage";
import { EmptyState } from "../common/EmptyState";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";
import { StickyActionBar } from "../common/StickyActionBar";
import { ReportContentModal } from "../moderation/ReportContentModal";
import { Breadcrumbs } from "../shell/Breadcrumbs";
import { CheckInModal } from "./CheckInModal";
import { eventCategoryIcon } from "./categoryIcon";
import { EventAccessibility, EventAccessRows } from "./EventAccessRows";
import { EventFeedbackPrompt } from "./EventFeedbackPrompt";
import { EventFeedbackSummary } from "./EventFeedbackSummary";
import { EventOfficerTools } from "./EventOfficerTools";
import { EventPosterLink } from "./EventPosterLink";
import { HiddenEventPage } from "./HiddenEventPage";
import { MyPassDialog } from "./MyPassDialog";
import {
  RsvpQuestionsSheet,
  type RsvpServerErrors,
  type RsvpSheetAction,
} from "./RsvpQuestionsSheet";

/**
 * Whether the student has anything to do on this event (an action or a reason to show).
 *
 * @param state - Derived row state.
 * @returns True when the action area should render.
 */
function hasEventActions(state: EventRowState): boolean {
  return (
    state.primary !== null ||
    state.secondary !== null ||
    state.checkInDisabledUntil !== null ||
    state.full
  );
}

/** Props for {@link WaitlistActions}. */
interface WaitlistActionsProps {
  event: CampusEvent;
  action: WaitlistAction;
  now: Date;
  onClaim: () => void;
  onGiveUp: () => void;
  onJoin: () => void;
  onLeave: () => void;
  isClaimPending: boolean;
  isCancelPending: boolean;
  isJoinPending: boolean;
  /** The message for the last failed waitlist action, or null. */
  errorMessage: string | null;
}

/**
 * The waitlist block for a viewer who is waiting, holds an offer, or can join a full event's
 * waitlist. It replaces the default RSVP and check-in actions for that viewer. One primary button
 * at most; the give-up and leave actions are quiet. Rendered twice (sticky bar and desktop card),
 * so it carries no ids.
 *
 * @param props - The waitlist action, the handlers and the pending flags.
 * @returns The status text and buttons for the action.
 */
const WaitlistActions: React.FC<WaitlistActionsProps> = ({
  event,
  action,
  now,
  onClaim,
  onGiveUp,
  onJoin,
  onLeave,
  isClaimPending,
  isCancelPending,
  isJoinPending,
  errorMessage,
}) => {
  const hours = event.offer_hours ?? null;
  return (
    <div className="flex flex-col gap-2">
      {action.kind === "claim" && (
        <>
          <p className="text-body text-text">
            {action.expiresAt
              ? `A spot opened. Claim it by ${offerDeadlineText(action.expiresAt, event.timezone, now)}`
              : "A spot opened. Claim it now."}
          </p>
          <Button size="lg" isLoading={isClaimPending} onClick={onClaim} className="w-full">
            Claim spot
          </Button>
          <Button size="lg" variant="tertiary" isLoading={isCancelPending} onClick={onGiveUp}>
            Give up this spot
          </Button>
        </>
      )}
      {action.kind === "leave" && (
        <>
          <p className="text-body text-text">{waitlistPositionText(action.position)}</p>
          <Button
            size="lg"
            variant="outline"
            isLoading={isCancelPending}
            onClick={onLeave}
            className="w-full"
          >
            Leave waitlist
          </Button>
        </>
      )}
      {action.kind === "join" && (
        <>
          <p className="text-body text-text">This event is full.</p>
          <p className="text-small text-muted">
            {event.waitlist_mode === "offer" && hours !== null
              ? `If a spot opens, you will have ${hours} ${pluralize(hours, "hour")} to claim it.`
              : "If a spot opens, you will be seated as soon as it is free."}
          </p>
          <Button size="lg" isLoading={isJoinPending} onClick={onJoin} className="w-full">
            Join waitlist
          </Button>
        </>
      )}
      {errorMessage && (
        <p role="alert" className="text-small text-danger-text">
          {errorMessage}
        </p>
      )}
    </div>
  );
};

/** Props for {@link EventActions}. */
interface EventActionsProps {
  event: CampusEvent;
  state: EventRowState;
  onCheckIn: () => void;
  onRsvp: () => void;
  onCancelRsvp: () => void;
  isRsvpPending: boolean;
  isCancelPending: boolean;
  hasError: boolean;
  /** Whether the student can open their pass for this event right now. */
  showPass: boolean;
  onShowPass: () => void;
}

/**
 * The student's actions for the event: one primary (RSVP or Check in), Cancel RSVP as a quiet
 * second action, and plain reason text when the primary is unavailable. Rendered twice (sticky
 * bar and desktop card), so ids come from `useId`.
 *
 * @param props - The event, its derived state and the handlers.
 * @returns The action stack, or null when the student has nothing to do.
 */
const EventActions: React.FC<EventActionsProps> = ({
  event,
  state,
  onCheckIn,
  onRsvp,
  onCancelRsvp,
  isRsvpPending,
  isCancelPending,
  hasError,
  showPass,
  onShowPass,
}) => {
  const reasonId = useId();
  if (!hasEventActions(state)) return null;

  return (
    <div className="flex flex-col gap-2">
      {state.primary === "check_in" && (
        <Button size="lg" onClick={onCheckIn} className="w-full">
          Check in
        </Button>
      )}
      {state.primary === "rsvp" && (
        <Button size="lg" isLoading={isRsvpPending} onClick={onRsvp} className="w-full">
          RSVP
        </Button>
      )}
      {state.checkInDisabledUntil && (
        <>
          <Button
            size="lg"
            variant="outline"
            disabled
            aria-describedby={reasonId}
            className="w-full"
          >
            Check in
          </Button>
          <p id={reasonId} className="text-small text-muted">
            Check-in opens {formatClockTime(state.checkInDisabledUntil, event.timezone)}
          </p>
        </>
      )}
      {state.full && <p className="text-body text-muted">This event is full.</p>}
      {state.secondary === "check_in" && (
        <Button size="lg" variant="outline" onClick={onCheckIn} className="w-full">
          Check in
        </Button>
      )}
      {state.secondary === "cancel_rsvp" && (
        <Button variant="tertiary" isLoading={isCancelPending} onClick={onCancelRsvp}>
          Cancel RSVP
        </Button>
      )}
      {showPass && (
        <Button variant="tertiary" onClick={onShowPass}>
          Show my pass
        </Button>
      )}
      {hasError && (
        <p role="alert" className="text-small text-danger-text">
          That did not go through. Try again.
        </p>
      )}
    </div>
  );
};

/**
 * The server's refusal of an RSVP, split into one message per question and one form-level message.
 * A refusal with no message at all, such as a 400 for a question added after the page loaded, gets
 * a plain line instead of the bare status text.
 *
 * @param error - The error the RSVP mutation threw.
 * @param questions - The event's questions, so a message keyed by question id reaches its field.
 * @returns The messages for the RSVP sheet.
 */
function rsvpFailure(error: unknown, questions: readonly EventQuestion[]): RsvpServerErrors {
  const mapped = apiFormErrors(
    error,
    questions.map((question) => question.id),
  );
  if (error instanceof ApiError && mapped.formError === `API Error ${error.status}`) {
    return { fields: mapped.fields, formError: "Check your answers and try again." };
  }
  return mapped;
}

export const EventDetailView: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const contextId = useCourseContext() ?? undefined;
  const { user } = useAuth();
  const now = useNow();

  const { copied: copiedShare, copyFailed, copy } = useCopyFeedback();
  const [isDownloadingCalendar, setIsDownloadingCalendar] = useState(false);
  const [calendarError, setCalendarError] = useState<string | null>(null);
  const [isCheckInOpen, setIsCheckInOpen] = useState(false);
  const [isPassOpen, setIsPassOpen] = useState(false);
  const [isReportOpen, setIsReportOpen] = useState(false);
  // The RSVP questions sheet, open for an RSVP or a waitlist join; null while closed.
  const [sheetAction, setSheetAction] = useState<RsvpSheetAction | null>(null);

  const { data: event, isLoading, isError, error: eventError } = useEvent(id, contextId);
  const { data: involvement, isLoading: isInvolvementLoading } = useInvolvement();

  const rsvpMutation = useRsvpEvent();
  const cancelRsvpMutation = useCancelRsvpEvent();
  const interestMutation = useSetEventInterest();
  const claimMutation = useClaimOffer();

  const backPath = contextId ? `/c/${contextId}/events` : "/events";

  const handleCopyShare = async () => {
    await copy(window.location.href);
  };

  const handleDownloadCalendar = async () => {
    if (!event) return;
    setIsDownloadingCalendar(true);
    setCalendarError(null);
    try {
      const { blob, filename } = await fetchEventCalendarIcs(event.id);
      saveBlob(blob, filename);
    } catch (error) {
      setCalendarError(
        error instanceof Error ? error.message : "Could not download the calendar file. Try again.",
      );
    } finally {
      setIsDownloadingCalendar(false);
    }
  };

  // A student who attended can still rate an event that was hidden from them since.
  const isHidden = eventError instanceof ApiError && eventError.status === 404;

  if (isLoading || (isHidden && isInvolvementLoading)) {
    return (
      <div role="status" aria-busy="true" className="mx-auto max-w-4xl space-y-4">
        <span className="sr-only">Loading event</span>
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-8 w-2/3" />
        <Skeleton className="h-5 w-1/2" />
        <Skeleton className="h-5 w-1/3" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }

  if (isError || !event) {
    const attended = isHidden
      ? involvement?.attendances.find((attendance) => attendance.registration.event.id === id)
      : undefined;
    const notFound = (
      <div className="mx-auto max-w-md pt-12">
        <EmptyState
          icon={<Calendar aria-hidden="true" />}
          title="Event not found"
          description="This event does not exist, or it was removed."
          action={
            <Link to={backPath}>
              <Button variant="primary">Back to events</Button>
            </Link>
          }
        />
      </div>
    );
    if (attended) {
      return <HiddenEventPage event={attended.registration.event} notFound={notFound} />;
    }
    // Only a 404 can mean that the student is not in the course yet.
    return isHidden ? <CourseAccess fallback={notFound} /> : notFound;
  }

  const checkIns = (involvement?.attendances ?? []).filter(
    (attendance) => attendance.registration.event.id === event.id,
  );
  const state = deriveEventRowState(event, attendanceSources(checkIns).get(event.id) ?? null, now);
  const waitlist = waitlistAction(event, now);
  const isOfficerOrAdmin = Boolean(user?.is_staff || event.can_manage);
  const hasEnded = new Date(event.ends_at) < now;
  const canShowPass =
    Boolean(event.is_registered) && event.status === "published" && now < new Date(event.ends_at);
  const clubPath = contextId
    ? `/c/${contextId}/clubs/${event.organization.slug}`
    : `/clubs/${event.organization.slug}`;
  const goingCount =
    event.capacity !== null
      ? `${event.active_registrations_count} of ${event.capacity} going`
      : `${event.active_registrations_count} going`;
  // Same rule as the list row: a status such as Going or Ended replaces the spots-left wording.
  const nearlyFull = state.status === null ? spotsLeftText(event.capacity, event.spots_left) : null;
  const goingText = nearlyFull ? `${goingCount} · ${nearlyFull}` : goingCount;

  // An event with questions opens the sheet for an RSVP or a waitlist join. One without questions
  // still registers in one tap.
  const questions = event.questions ?? [];
  const openRsvp = (action: RsvpSheetAction) => {
    if (questions.length === 0) {
      rsvpMutation.mutate({ eventId: event.id });
      return;
    }
    rsvpMutation.reset();
    setSheetAction(action);
  };
  const closeSheet = () => {
    setSheetAction(null);
    rsvpMutation.reset();
  };
  const submitRsvp = (answers: RsvpAnswers) => {
    rsvpMutation.mutate({ eventId: event.id, answers }, { onSuccess: () => setSheetAction(null) });
  };
  const rsvpServerErrors: RsvpServerErrors = rsvpMutation.isError
    ? rsvpFailure(rsvpMutation.error, questions)
    : { fields: {}, formError: null };

  // Whichever waitlist action failed last, so a failed "Give up" shows its message too. While the
  // sheet is open, an RSVP failure shows inside the sheet instead.
  const failedWaitlistAction = [claimMutation, cancelRsvpMutation, rsvpMutation].find(
    (mutation) => mutation.isError && (sheetAction === null || mutation !== rsvpMutation),
  );
  const actions = waitlist ? (
    <WaitlistActions
      event={event}
      action={waitlist}
      now={now}
      onClaim={() => claimMutation.mutate(event.id)}
      onGiveUp={() => cancelRsvpMutation.mutate(event.id)}
      onJoin={() => openRsvp("waitlist")}
      onLeave={() => cancelRsvpMutation.mutate(event.id)}
      isClaimPending={claimMutation.isPending}
      isCancelPending={cancelRsvpMutation.isPending}
      isJoinPending={rsvpMutation.isPending}
      errorMessage={failedWaitlistAction ? requestErrorMessage(failedWaitlistAction.error) : null}
    />
  ) : (
    <EventActions
      event={event}
      state={state}
      onCheckIn={() => setIsCheckInOpen(true)}
      onRsvp={() => openRsvp("rsvp")}
      onCancelRsvp={() => cancelRsvpMutation.mutate(event.id)}
      isRsvpPending={rsvpMutation.isPending}
      isCancelPending={cancelRsvpMutation.isPending}
      hasError={(rsvpMutation.isError && sheetAction === null) || cancelRsvpMutation.isError}
      showPass={canShowPass}
      onShowPass={() => setIsPassOpen(true)}
    />
  );
  const hasActions = waitlist !== null || hasEventActions(state);

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <Breadcrumbs items={[{ label: "Events", to: backPath }, { label: event.title }]} />

      <CoverImage
        src={event.cover_url}
        alt=""
        toneKey={eventToneKey(event)}
        loading="eager"
        icon={eventCategoryIcon(event.category)}
        className="aspect-[16/5] w-full rounded-control border border-border"
        fallbackClassName="h-24 w-full rounded-control border border-border sm:h-32"
      />

      <header className="space-y-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h1 className="text-title text-text">{event.title}</h1>
          {state.status && <StatusBadge status={state.status} />}
        </div>
        <ul className="space-y-1 text-body text-text">
          <li className="flex items-start gap-2">
            <CalendarClock className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
            <span>
              {formatEventDayHeading(event.starts_at, event.timezone, now)},{" "}
              {formatEventTimeRange(event.starts_at, event.ends_at, event.timezone)}
              {event.source === "imported" && " · Imported"}
            </span>
          </li>
          {event.series && (
            <li className="flex items-start gap-2">
              <Repeat className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
              <span>Part of a series: {event.series.summary}</span>
            </li>
          )}
          {event.location && (
            <li className="flex items-start gap-2">
              <MapPin className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
              <span>{event.location}</span>
            </li>
          )}
          <EventAccessRows event={event} />
          <li className="flex items-start gap-2">
            <Users className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
            <span>{goingText}</span>
          </li>
          <li>
            <Link
              to={clubPath}
              className="inline-flex min-h-11 items-center gap-2 text-link hover:underline"
            >
              <OrganizationLogo
                name={event.organization.name}
                logoUrl={event.organization.logo_url}
                decorative
                className="size-5 shrink-0 rounded-badge"
                textClassName="text-caption"
              />
              {event.co_hosts && event.co_hosts.length > 0
                ? hostedByLine(event.organization, event.co_hosts)
                : event.organization.name}
            </Link>
          </li>
        </ul>
      </header>

      <div className="grid gap-8 pt-2 md:grid-cols-[minmax(0,1fr)_20rem]">
        <section aria-labelledby="event-details-heading" className="min-w-0 space-y-3">
          <p className="text-small text-muted">{eventCategoryLabel(event.category)}</p>
          <h2 id="event-details-heading" className="text-heading text-text">
            Details
          </h2>
          <p className="max-w-prose whitespace-pre-line text-body text-text">{event.description}</p>
          <div className="flex flex-wrap items-center gap-3">
            {event.status === "published" && !hasEnded && (
              <Button
                variant={event.is_interested ? "secondary" : "outline"}
                aria-pressed={Boolean(event.is_interested)}
                isLoading={interestMutation.isPending}
                onClick={() =>
                  interestMutation.mutate({ eventId: event.id, interested: !event.is_interested })
                }
              >
                {event.is_interested ? (
                  <BookmarkCheck className="size-4" aria-hidden="true" />
                ) : (
                  <Bookmark className="size-4" aria-hidden="true" />
                )}
                <span>Interested</span>
              </Button>
            )}
            <Button variant="tertiary" onClick={() => void handleCopyShare()}>
              <Link2 className="size-4" aria-hidden="true" />
              <span>{copiedShare ? "Link copied" : "Copy link"}</span>
            </Button>
            {event.can_manage && <EventPosterLink eventId={event.id} />}
            <Button
              variant="tertiary"
              isLoading={isDownloadingCalendar}
              onClick={() => void handleDownloadCalendar()}
            >
              <Calendar className="size-4" aria-hidden="true" />
              <span>Add to calendar</span>
            </Button>
            <Button
              variant="tertiary"
              aria-label="Report this event"
              onClick={() => setIsReportOpen(true)}
            >
              Report
            </Button>
          </div>
          {copyFailed && (
            <p role="alert" className="text-small text-danger-text">
              Could not copy to clipboard.
            </p>
          )}
          {interestMutation.isError && (
            <p role="alert" className="text-small text-danger-text">
              That did not go through. Try again.
            </p>
          )}
          {calendarError && (
            <Alert
              variant="danger"
              action={
                <Button
                  variant="tertiary"
                  size="sm"
                  onClick={() => setCalendarError(null)}
                  aria-label="Dismiss calendar error"
                >
                  Dismiss
                </Button>
              }
            >
              {calendarError}
            </Alert>
          )}
          <EventAccessibility notes={event.accessibility_notes} />
          {/* Shown for a voided check-in too: the server decides who may rate, and one voided after
              the event ended still counts. The prompt renders nothing for anyone else. */}
          {hasEnded && checkIns.length > 0 && (
            <EventFeedbackPrompt eventId={event.id} timeZone={event.timezone} />
          )}
        </section>

        <aside className="min-w-0 space-y-4 md:order-last">
          {hasActions && (
            <div className="hidden rounded-card border border-border p-4 md:block">{actions}</div>
          )}
          {isOfficerOrAdmin && <EventOfficerTools event={event} />}
          {event.can_manage &&
            hasEnded &&
            event.status === "published" &&
            // Nobody can rate an imported event.
            event.source !== "imported" && <EventFeedbackSummary eventId={event.id} />}
        </aside>
      </div>

      {hasActions && <StickyActionBar>{actions}</StickyActionBar>}

      <CheckInModal event={event} isOpen={isCheckInOpen} onClose={() => setIsCheckInOpen(false)} />
      <MyPassDialog event={event} isOpen={isPassOpen} onClose={() => setIsPassOpen(false)} />
      <ReportContentModal
        isOpen={isReportOpen}
        onClose={() => setIsReportOpen(false)}
        targetType="event"
        targetId={event.id}
        targetTitle={event.title}
      />
      {questions.length > 0 && (
        <RsvpQuestionsSheet
          isOpen={sheetAction !== null}
          action={sheetAction ?? "rsvp"}
          eventTitle={event.title}
          questions={questions}
          isPending={rsvpMutation.isPending}
          serverErrors={rsvpServerErrors}
          onSubmit={submitRsvp}
          onClose={closeSheet}
        />
      )}
    </div>
  );
};
