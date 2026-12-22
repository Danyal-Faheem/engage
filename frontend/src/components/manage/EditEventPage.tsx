/**
 * Edit event at /manage/events/:id/edit. The officers of the hosting club and of a co-host club,
 * and campus staff, change an event's details here. A date of a repeating event can change alone,
 * or its shared details can change for every upcoming date; only the hosting club's officers may
 * change a repeating event. The picture stays in Officer tools, and RSVP questions are not edited.
 */

import { Calendar, MoveLeft } from "lucide-react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useEvent, useUpdateEvent, useUpdateEventSeries } from "../../hooks/useEvents";
import { apiFormErrors } from "../../lib/api";
import {
  changedFields,
  EVENT_EDIT_KEYS,
  type EventFormKey,
  type EventFormValues,
  eventToFormValues,
  formValuesToEventWrite,
  requiredTextProblems,
  SERIES_TEMPLATE_EDIT_KEYS,
  scheduleProblems,
  singleDateReason,
} from "../../lib/eventForm";
import type { CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { ForbiddenPage } from "../common/ForbiddenPage";
import { FormErrorSummary, FormFooter, FormSection } from "../common/FormParts";
import {
  EVENT_FIELD_LABELS,
  EVENT_FORM_FIELDS,
  EventAccessFields,
  EventBasicsFields,
  EventCapacityFields,
  EventScheduleFields,
} from "./EventFormFields";
import { ManageLoading } from "./ManageGuards";

/** Which dates a change applies to: this date only, or the shared details of every upcoming date. */
type EditScope = "this" | "all";

/** The two answers to "Change", with the date each one changes. */
const SCOPE_OPTIONS: { value: EditScope; label: string }[] = [
  { value: "this", label: "This event only" },
  { value: "all", label: "All events in this series" },
];

/** The copy that explains a time or place change to a date that people may be going to. */
const TIME_PLACE_NOTICE =
  "People who RSVP'd or marked Interested get a notice when the time or place changes.";

/** The copy that explains a join link change to a date that RSVPs have already seen. */
const JOIN_LINK_NOTICE = "People who RSVP'd get a notice when a join link is added or changed.";

/**
 * Loads the event, then shows the form, or the reason it cannot be edited.
 *
 * @returns The edit page.
 */
export const EditEventPage: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const eventQuery = useEvent(id);

  if (eventQuery.isPending) return <ManageLoading />;
  if (eventQuery.isError || !eventQuery.data) {
    return (
      <div className="mx-auto max-w-md pt-12">
        <EmptyState
          icon={<Calendar aria-hidden="true" />}
          title="Event not found"
          description="This event does not exist, or it was removed."
          action={
            <Link to="/events">
              <Button variant="primary">Back to events</Button>
            </Link>
          }
        />
      </div>
    );
  }
  const event = eventQuery.data;
  if (!event.can_manage) {
    return (
      <ForbiddenPage
        title="You can't edit this event"
        description="Only the club's officers and campus staff can edit it."
      />
    );
  }
  if (event.status === "cancelled") {
    return (
      <div className="mx-auto max-w-md pt-12">
        <EmptyState
          title="Cancelled events can't be edited."
          description="A cancelled event keeps the details it had when it was cancelled."
          action={
            <Link to={`/events/${event.id}`}>
              <Button variant="primary">Back to event</Button>
            </Link>
          }
        />
      </div>
    );
  }
  return <EditEventForm event={event} />;
};

/** Props for {@link EditEventForm}. */
interface EditEventFormProps {
  /** The event being edited, as its managers see it. */
  event: CampusEvent;
}

/**
 * The edit form. It starts from the event's values and sends only the fields that changed.
 *
 * @param props - The event being edited.
 * @returns The form, or a note when a co-host's officers may not change the repeating event.
 */
const EditEventForm: React.FC<EditEventFormProps> = ({ event }) => {
  const navigate = useNavigate();
  const formRef = useRef<HTMLFormElement>(null);
  // The values as the event was loaded. Changes are sent as the difference from these.
  const [initial] = useState<EventFormValues>(() => eventToFormValues(event));
  const [values, setValues] = useState<EventFormValues>(initial);
  const [scope, setScope] = useState<EditScope>("this");
  // The moment the form loaded, which decides whether a date has already started.
  const [loadedAt] = useState(() => new Date());
  const [clientErrors, setClientErrors] = useState<Partial<Record<EventFormKey, string>>>({});
  const updateMutation = useUpdateEvent();
  const updateSeriesMutation = useUpdateEventSeries();
  const isSaving = updateMutation.isPending || updateSeriesMutation.isPending;
  const submitError = updateMutation.error ?? updateSeriesMutation.error;
  const serverErrors = apiFormErrors(submitError, EVENT_FORM_FIELDS);

  // Move focus to the first rejected field after each failed save.
  useEffect(() => {
    if (submitError || Object.keys(clientErrors).length > 0) {
      formRef.current?.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
    }
  }, [submitError, clientErrors]);

  const messageFor = (key: EventFormKey): string | undefined =>
    serverErrors.fields[key] ?? clientErrors[key];

  const summaryErrors = EVENT_FIELD_LABELS.flatMap(([key, id, label]) => {
    const message = messageFor(key);
    return message ? [{ id, label, message }] : [];
  });

  const update = <K extends EventFormKey>(key: K, value: EventFormValues[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const series = event.series ?? null;
  // A co-host's officers may run the event but not its repeating dates, which the server refuses.
  const seriesLocked = series !== null && event.is_host_manager !== true;
  // A date changed on its own, or one that has started, is not offered the "all events" change.
  const singleDateOnly = singleDateReason(event, loadedAt);
  const allDatesOffered = series !== null && singleDateOnly === null;
  const effectiveScope: EditScope = allDatesOffered ? scope : "this";
  const timesDisabled = series !== null && effectiveScope === "all";
  // No change notice goes out once the event has ended, so the hints say nothing about one then.
  // The payload has no interest count, so the time or place hint shows for every upcoming event.
  const isPublishedUpcoming =
    event.status === "published" && Date.parse(event.ends_at) >= loadedAt.getTime();
  const changeHint = isPublishedUpcoming ? TIME_PLACE_NOTICE : undefined;
  const linkChangeHint =
    isPublishedUpcoming && (event.active_registrations_count ?? 0) > 0
      ? JOIN_LINK_NOTICE
      : undefined;

  const handleSave = (submit: React.FormEvent<HTMLFormElement>) => {
    submit.preventDefault();
    // A server error from the last attempt must not outlive the app's own checks on this one.
    updateMutation.reset();
    updateSeriesMutation.reset();
    const problems = { ...requiredTextProblems(values), ...scheduleProblems(values) };
    setClientErrors(problems);
    if (Object.keys(problems).length > 0) return;

    const before = formValuesToEventWrite(initial);
    const after = formValuesToEventWrite(values);
    const leave = () => navigate(`/events/${event.id}`);
    if (series && effectiveScope === "all") {
      const data = changedFields(before, after, SERIES_TEMPLATE_EDIT_KEYS);
      if (Object.keys(data).length === 0) return leave();
      updateSeriesMutation.mutate(
        { id: series.id, scope: "all", occurrenceId: null, data },
        { onSuccess: leave },
      );
      return;
    }
    const data = changedFields(before, after, EVENT_EDIT_KEYS);
    if (Object.keys(data).length === 0) return leave();
    if (series) {
      updateSeriesMutation.mutate(
        { id: series.id, scope: "this", occurrenceId: event.id, data },
        { onSuccess: leave },
      );
      return;
    }
    updateMutation.mutate({ id: event.id, data }, { onSuccess: leave });
  };

  return (
    <div className="max-w-[640px] mx-auto space-y-6">
      <Link
        to={`/events/${event.id}`}
        className="inline-flex items-center gap-1.5 text-small font-semibold text-muted hover:text-text transition-colors"
      >
        <MoveLeft className="w-4 h-4" aria-hidden="true" />
        <span>Back to event</span>
      </Link>

      <div className="space-y-2">
        <h1 className="text-title text-text">Edit event</h1>
        <p className="text-body text-text">Club: {event.organization.name}</p>
      </div>

      {seriesLocked ? (
        <Alert variant="info" title="This repeating event is changed by its hosting club">
          Only the officers of the club that hosts it can change its dates. Ask them to make this
          change.
        </Alert>
      ) : (
        // noValidate: the app's own messages, not the browser's, explain a bad field.
        <form ref={formRef} onSubmit={handleSave} noValidate className="space-y-8">
          <FormErrorSummary
            errors={summaryErrors}
            formError={serverErrors.formError ?? undefined}
          />

          {series && (
            <FormSection legend="Change">
              {allDatesOffered ? (
                <div className="space-y-1">
                  {SCOPE_OPTIONS.map((option) => (
                    <label
                      key={option.value}
                      className="flex min-h-11 cursor-pointer items-center gap-3 rounded-control px-1 py-2"
                    >
                      <input
                        type="radio"
                        name="event-edit-scope"
                        value={option.value}
                        checked={effectiveScope === option.value}
                        onChange={() => setScope(option.value)}
                        className="size-4 shrink-0 accent-primary"
                      />
                      <span className="text-body text-text">{option.label}</span>
                    </label>
                  ))}
                </div>
              ) : (
                <p className="text-small text-muted">{singleDateOnly}</p>
              )}
            </FormSection>
          )}

          <FormSection legend="Basics">
            <EventBasicsFields values={values} update={update} messageFor={messageFor} />
          </FormSection>

          <FormSection legend="Schedule">
            {timesDisabled && (
              <p className="text-small text-muted">Times change one date at a time.</p>
            )}
            <EventScheduleFields
              values={values}
              update={update}
              messageFor={messageFor}
              timesDisabled={timesDisabled}
              changeHint={changeHint}
              savedTimeZone={event.timezone}
            />
          </FormSection>

          <FormSection legend="Getting there">
            <EventAccessFields
              values={values}
              update={update}
              messageFor={messageFor}
              changeHint={linkChangeHint}
            />
          </FormSection>

          <FormSection legend="Spots and waitlist">
            <EventCapacityFields values={values} update={update} messageFor={messageFor} />
          </FormSection>

          <div className="space-y-1 text-small text-muted">
            <p>RSVP questions can't be changed here.</p>
            <p>Change the picture from Officer tools on the event page.</p>
          </div>

          <FormFooter>
            <Button
              type="button"
              variant="tertiary"
              onClick={() => navigate(`/events/${event.id}`)}
            >
              Cancel
            </Button>
            <Button type="submit" variant="primary" isLoading={isSaving}>
              Save changes
            </Button>
          </FormFooter>
        </form>
      )}
    </div>
  );
};
