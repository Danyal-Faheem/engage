/**
 * Event form at /manage/events/new. Campus staff can host under any active club; officers can
 * host only under the clubs they run. New events are saved as drafts and published from their
 * detail page.
 */

import { Calendar, MoveLeft } from "lucide-react";
import type React from "react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { useCreateEvent, useCreateEventSeries } from "../../hooks/useEvents";
import { useUploadMedia } from "../../hooks/useMedia";
import { useManageableOrganizations } from "../../hooks/useOrganizations";
import { ApiError, apiFormErrors } from "../../lib/api";
import {
  isChoiceKind,
  MAX_QUESTIONS,
  newQuestionDraft,
  QUESTION_KIND_LABELS,
  QUESTION_KINDS,
  type QuestionDraft,
  type QuestionDraftErrors,
  toQuestionPayload,
  validateQuestionDraft,
} from "../../lib/eventQuestions";
import {
  browserTimeZone,
  listTimeZones,
  toWallClockInput,
  zonedWallClockToIso,
} from "../../lib/eventTime";
import { EVENT_CATEGORY_LABELS } from "../../lib/labels";
import { mediaUploadForm, type RememberedUpload, uploadOnce } from "../../lib/media";
import {
  buildRepeatRule,
  MAX_REPEAT_COUNT,
  type RepeatEnd,
  type RepeatFrequency,
  repeatLabel,
} from "../../lib/recurrence";
import {
  DEFAULT_OFFER_HOURS,
  MAX_OFFER_HOURS,
  offerHoursError,
  type WaitlistChoice,
  waitlistWrite,
} from "../../lib/waitlist";
import type {
  EventAudience,
  EventCategory,
  EventQuestionKind,
  EventSeriesWrite,
  EventWrite,
} from "../../types";
import { ClubImageField, type ImageDraft } from "../clubs/ClubImageField";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { controlClassName, FormField } from "../common/FormField";
import { FormErrorSummary, FormFooter, FormSection } from "../common/FormParts";

/** Editable event fields. Date and time values are wall clock times in `timezone`. */
interface EventFormValues {
  organization: string;
  title: string;
  description: string;
  category: EventCategory;
  audience: EventAudience;
  timezone: string;
  starts_at: string;
  ends_at: string;
  location: string;
  /** Blank means no limit. */
  capacity: string;
  /** What happens when the event is full; only asked when a capacity is set. */
  waitlist: WaitlistChoice;
  /** Hours to claim an offered spot, as typed. */
  offer_hours: string;
  /** How the event repeats. `none` creates one event. */
  repeat: RepeatFrequency;
  /** How a repeat ends: after a number of dates, or on a date. */
  repeatEnd: "count" | "date";
  /** Number of dates in the repeat, as typed. */
  repeatCount: string;
  /** Last date of the repeat (`YYYY-MM-DD`), as typed. */
  repeatUntil: string;
}

type EventFormKey = keyof EventFormValues;

const FORM_FIELDS: readonly string[] = [
  "organization",
  "title",
  "description",
  "category",
  "audience",
  "timezone",
  "starts_at",
  "ends_at",
  "location",
  "capacity",
  "offer_hours",
];

/** Field key, control id and label for the error summary, in form order. */
const FIELD_LABELS: readonly [EventFormKey, string, string][] = [
  ["organization", "event-organization", "Club"],
  ["title", "event-title", "Title"],
  ["category", "event-category", "Category"],
  ["audience", "event-audience", "Who can attend"],
  ["description", "event-description", "Description"],
  ["timezone", "event-timezone", "Time zone"],
  ["starts_at", "event-starts", "Starts"],
  ["ends_at", "event-ends", "Ends"],
  ["repeat", "event-repeat", "Repeats"],
  ["repeatCount", "event-repeat-count", "Number of times"],
  ["repeatUntil", "event-repeat-until", "Last date"],
  ["location", "event-location", "Location"],
  ["capacity", "event-capacity", "Capacity"],
  ["offer_hours", "event-offer-hours", "Hours to claim the spot"],
];

/** The repeat choices, in the order the Repeats select lists them. */
const REPEAT_FREQUENCIES: RepeatFrequency[] = ["none", "daily", "weekly", "biweekly", "monthly"];

/** The two ways a repeat can end, with the label of each. */
const REPEAT_END_OPTIONS: { value: "count" | "date"; label: string }[] = [
  { value: "count", label: "After a number of times" },
  { value: "date", label: "On a date" },
];

/** The three answers to "When the event is full", with the plain line each one explains. */
const WAITLIST_OPTIONS: { value: WaitlistChoice; label: string; hint: string }[] = [
  {
    value: "closed",
    label: "Close registration",
    hint: "No one can sign up once the event is full.",
  },
  {
    value: "auto",
    label: "Waitlist, promote automatically",
    hint: "The next person on the waitlist gets the spot as soon as one opens.",
  },
  {
    value: "offer",
    label: "Waitlist, offer the spot",
    hint: "When a spot opens, the next person is offered it and has a set time to claim it.",
  },
];

const CATEGORY_OPTIONS = Object.keys(EVENT_CATEGORY_LABELS) as EventCategory[];

const AUDIENCE_OPTIONS: { value: EventAudience; label: string }[] = [
  { value: "campus", label: "Anyone on campus" },
  { value: "member", label: "Club members only" },
];

const TWO_HOURS_MS = 2 * 60 * 60 * 1000;

/** Shown when the server refuses a question the form could not place on one field. */
const QUESTIONS_SAVE_FAILED =
  "One of the questions could not be saved. Check each question and try again.";

/** A question on the create form: its draft and a stable id for its keys and field ids. */
interface QuestionRow {
  id: number;
  draft: QuestionDraft;
}

/**
 * The id prefix shared by one question's fields, so the error summary can link to them.
 *
 * @param id - The question's stable row id.
 * @returns The prefix for its field ids.
 */
function questionFieldBase(id: number): string {
  return `event-question-${id}`;
}

/** Props for {@link QuestionEditor}. */
interface QuestionEditorProps {
  /** The question and its stable id. */
  row: QuestionRow;
  /** One-based position in the list, for the legend. */
  number: number;
  /** Messages for the fields that failed; empty until the first submit. */
  errors: QuestionDraftErrors;
  /** Applies a change to this question's draft. */
  onChange: (change: Partial<QuestionDraft>) => void;
  /** Removes this question from the form. */
  onRemove: () => void;
}

/**
 * One question on the create form: its answer type, text, options for a choice, help text or
 * agreement text, whether it is required, and a remove button. Each question is its own fieldset,
 * so the "Question" and "Options" fields of different questions are told apart.
 *
 * @param props - The question, its errors and the change and remove handlers.
 * @returns The question's fieldset.
 */
const QuestionEditor: React.FC<QuestionEditorProps> = ({
  row,
  number,
  errors,
  onChange,
  onRemove,
}) => {
  const { draft } = row;
  const base = questionFieldBase(row.id);
  const isAgreement = draft.kind === "checkbox_ack";
  return (
    <fieldset className="min-w-0 space-y-4 rounded-card border border-border p-4">
      <legend className="px-1 text-body font-semibold text-text">Question {number}</legend>
      <FormField id={`${base}-type`} label="Answer type">
        {(a11y) => (
          <select
            {...a11y}
            value={draft.kind}
            onChange={(e) => onChange({ kind: e.target.value as EventQuestionKind })}
            className={controlClassName}
          >
            {QUESTION_KINDS.map((kind) => (
              <option key={kind} value={kind}>
                {QUESTION_KIND_LABELS[kind]}
              </option>
            ))}
          </select>
        )}
      </FormField>
      <FormField
        id={`${base}-label`}
        label={isAgreement ? "Checkbox label" : "Question"}
        error={errors.label}
      >
        {(a11y) => (
          <input
            {...a11y}
            type="text"
            value={draft.label}
            onChange={(e) => onChange({ label: e.target.value })}
            className={controlClassName}
          />
        )}
      </FormField>
      {isChoiceKind(draft.kind) && (
        <FormField
          id={`${base}-options`}
          label="Options"
          hint="One option per line. Add at least two."
          error={errors.options}
        >
          {(a11y) => (
            <textarea
              {...a11y}
              rows={4}
              value={draft.options}
              onChange={(e) => onChange({ options: e.target.value })}
              className={`${controlClassName} resize-y`}
            />
          )}
        </FormField>
      )}
      <FormField
        id={`${base}-help`}
        label={isAgreement ? "Agreement text" : "Help text"}
        optional
        hint={
          isAgreement ? "Shown in a box that attendees can scroll before they agree." : undefined
        }
        error={errors.helpText}
      >
        {(a11y) => (
          <textarea
            {...a11y}
            rows={3}
            value={draft.helpText}
            onChange={(e) => onChange({ helpText: e.target.value })}
            className={`${controlClassName} resize-y`}
          />
        )}
      </FormField>
      <label className="flex min-h-11 cursor-pointer items-center gap-3">
        <input
          type="checkbox"
          checked={draft.required}
          onChange={(e) => onChange({ required: e.target.checked })}
          className="size-4 shrink-0 accent-primary"
        />
        <span className="text-body text-text">Required to RSVP</span>
      </label>
      <div>
        <Button type="button" variant="tertiary" onClick={onRemove}>
          Remove question
        </Button>
      </div>
    </fieldset>
  );
};

/**
 * Starting values: tomorrow at 6 PM for two hours, in the viewer's own zone.
 *
 * @param zone - Zone the defaults are expressed in.
 * @returns Initial form state.
 */
function initialValues(zone: string): EventFormValues {
  const start = new Date();
  start.setDate(start.getDate() + 1);
  start.setHours(18, 0, 0, 0);
  return {
    organization: "",
    title: "",
    description: "",
    category: "workshop",
    audience: "campus",
    timezone: zone,
    starts_at: toWallClockInput(start, zone),
    ends_at: toWallClockInput(new Date(start.getTime() + TWO_HOURS_MS), zone),
    location: "",
    capacity: "",
    waitlist: "closed",
    offer_hours: String(DEFAULT_OFFER_HOURS),
    repeat: "none",
    repeatEnd: "count",
    repeatCount: "4",
    repeatUntil: "",
  };
}

/**
 * Schedules an event under a club and opens its draft detail page on success. Times are
 * converted from the chosen time zone to UTC before they are sent.
 *
 * @returns Event creation form page.
 */
export const CreateEventPage: React.FC = () => {
  const navigate = useNavigate();
  const formRef = useRef<HTMLFormElement>(null);
  const [searchParams] = useSearchParams();
  const { user } = useAuth();
  const isStaff = Boolean(user?.is_staff);
  const zones = useMemo(() => listTimeZones(), []);
  // A course space's "Create event" link preselects its club and the members-only audience.
  const [values, setValues] = useState<EventFormValues>(() => {
    const defaults = initialValues(browserTimeZone());
    return {
      ...defaults,
      organization: searchParams.get("organization") ?? defaults.organization,
      audience: searchParams.get("audience") === "member" ? "member" : defaults.audience,
    };
  });
  // `questions` is a marker that some question failed; the question fields carry the messages.
  const [clientErrors, setClientErrors] = useState<
    Partial<Record<EventFormKey | "questions", string>>
  >({});
  // Questions for attendees (single events only). Their errors show after the first submit.
  const [questions, setQuestions] = useState<QuestionRow[]>([]);
  const nextQuestionId = useRef(0);
  const [questionErrorsShown, setQuestionErrorsShown] = useState(false);
  const clubs = useManageableOrganizations({ isStaff, enabled: true });
  const createMutation = useCreateEvent();
  const createSeriesMutation = useCreateEventSeries();
  const uploadMutation = useUploadMedia();
  // An optional cover, uploaded when the event is created. The server attaches it by id.
  const [coverDraft, setCoverDraft] = useState<ImageDraft>({ kind: "keep" });
  const [coverError, setCoverError] = useState<string | null>(null);
  // The last picture sent, so a retry after a validation error attaches it instead of sending it.
  const coverUpload = useRef<RememberedUpload<{ id: string }> | null>(null);
  const isSubmitting =
    createMutation.isPending || createSeriesMutation.isPending || uploadMutation.isPending;
  const submitError = createMutation.error ?? createSeriesMutation.error;
  // The request helper flattens a nested question error into text no one can read, so it is
  // replaced by one plain message before the errors are mapped to fields.
  const submitFailure =
    submitError instanceof ApiError && submitError.fields?.questions
      ? new ApiError(
          submitError.status,
          submitError.code,
          { ...submitError.fields, questions: [QUESTIONS_SAVE_FAILED] },
          submitError.message,
        )
      : submitError;
  // The server names a bad repeat rule `rrule`; it is shown next to the Repeats control.
  const serverErrors = apiFormErrors(submitFailure, [...FORM_FIELDS, "rrule"]);

  // Move focus to the first rejected field after each failed submit.
  useEffect(() => {
    if (submitError || Object.keys(clientErrors).length > 0) {
      formRef.current?.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
    }
  }, [submitError, clientErrors]);

  const messageFor = (key: EventFormKey): string | undefined =>
    serverErrors.fields[key] ??
    clientErrors[key] ??
    (key === "repeat" ? serverErrors.fields.rrule : undefined);

  const summaryErrors = FIELD_LABELS.flatMap(([key, id, label]) => {
    const message = messageFor(key);
    return message ? [{ id, label, message }] : [];
  });

  // Questions are checked and sent only when the event does not repeat; a repeat hides them.
  const questionRows =
    values.repeat === "none"
      ? questions.map((row, index) => ({
          row,
          number: index + 1,
          errors: questionErrorsShown ? validateQuestionDraft(row.draft) : {},
        }))
      : [];
  const questionSummary = questionRows.flatMap(({ row, number, errors }) => {
    const label = `Question ${number}`;
    const base = questionFieldBase(row.id);
    return [
      ...(errors.label ? [{ id: `${base}-label`, label, message: errors.label }] : []),
      ...(errors.options ? [{ id: `${base}-options`, label, message: errors.options }] : []),
      ...(errors.helpText ? [{ id: `${base}-help`, label, message: errors.helpText }] : []),
    ];
  });

  const addQuestion = () => {
    nextQuestionId.current += 1;
    const id = nextQuestionId.current;
    setQuestions((prev) => [...prev, { id, draft: newQuestionDraft() }]);
  };

  const changeQuestion = (id: number, change: Partial<QuestionDraft>) => {
    setQuestions((prev) =>
      prev.map((row) => (row.id === id ? { ...row, draft: { ...row.draft, ...change } } : row)),
    );
  };

  const removeQuestion = (id: number) => {
    setQuestions((prev) => prev.filter((row) => row.id !== id));
  };

  const update = <K extends EventFormKey>(key: K, value: EventFormValues[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setQuestionErrorsShown(true);
    const startsAt = zonedWallClockToIso(values.starts_at, values.timezone);
    const endsAt = zonedWallClockToIso(values.ends_at, values.timezone);
    const errors: Partial<Record<EventFormKey | "questions", string>> = {};
    if (!startsAt) errors.starts_at = "Enter a start date and time.";
    if (!endsAt) errors.ends_at = "Enter an end date and time.";
    if (startsAt && endsAt && Date.parse(endsAt) <= Date.parse(startsAt)) {
      errors.ends_at = "The event must end after it starts.";
    }
    const hasCapacity = values.capacity.trim() !== "";
    if (hasCapacity && values.waitlist === "offer") {
      const hoursError = offerHoursError(values.offer_hours);
      if (hoursError) errors.offer_hours = hoursError;
    }
    let rrule: string | null = null;
    if (values.repeat !== "none") {
      const end: RepeatEnd =
        values.repeatEnd === "date"
          ? { kind: "date", date: values.repeatUntil }
          : { kind: "count", count: values.repeatCount };
      const built = buildRepeatRule(values.repeat, values.starts_at.slice(0, 10), end);
      if (built.problem) {
        const key: EventFormKey =
          built.problem.target === "frequency"
            ? "repeat"
            : built.problem.target === "count"
              ? "repeatCount"
              : "repeatUntil";
        errors[key] = built.problem.message;
      }
      rrule = built.rrule;
    }
    if (values.repeat !== "none" && questions.length > 0) {
      errors.repeat =
        "Questions are not saved with a repeating event. Set Repeats to Doesn't repeat to remove them.";
    } else if (questions.some((row) => Object.keys(validateQuestionDraft(row.draft)).length > 0)) {
      errors.questions = "Fix the questions before you create the event.";
    }
    setClientErrors(errors);
    if (!startsAt || !endsAt || Object.keys(errors).length > 0) return;

    if (rrule) {
      // A repeating event is one series: the server creates each date from the same details.
      const seriesPayload: EventSeriesWrite = {
        organization: values.organization,
        rrule,
        title: values.title,
        description: values.description,
        category: values.category,
        audience: values.audience,
        starts_at: startsAt,
        ends_at: endsAt,
        timezone: values.timezone,
        location: values.location,
        capacity: hasCapacity ? Number(values.capacity) : null,
        ...waitlistWrite(values.waitlist, hasCapacity, Number(values.offer_hours)),
      };
      void sendWithCover((coverId) => {
        createSeriesMutation.mutate(
          coverId ? { ...seriesPayload, cover_id: coverId } : seriesPayload,
          {
            onSuccess: () => {
              navigate("/events");
            },
          },
        );
      });
      return;
    }

    const questionPayload = toQuestionPayload(questions.map((row) => row.draft));
    const payload: EventWrite = {
      organization: values.organization,
      title: values.title,
      description: values.description,
      category: values.category,
      audience: values.audience,
      starts_at: startsAt,
      ends_at: endsAt,
      timezone: values.timezone,
      location: values.location,
      capacity: hasCapacity ? Number(values.capacity) : null,
      ...waitlistWrite(values.waitlist, hasCapacity, Number(values.offer_hours)),
      ...(questionPayload.length > 0 ? { questions: questionPayload } : {}),
    };
    void sendWithCover((coverId) => {
      createMutation.mutate(coverId ? { ...payload, cover_id: coverId } : payload, {
        onSuccess: (created) => {
          navigate(`/events/${created.id}`);
        },
      });
    });
  };

  /**
   * Uploads the chosen cover, then hands its id to `send`. Nothing is created when the upload
   * fails, so the person can pick another picture and submit again. A picture already uploaded
   * for this club is reused, so a retry after a validation error does not send it again.
   *
   * @param send - Creates the event; receives the uploaded cover id, or null for no cover.
   */
  const sendWithCover = async (send: (coverId: string | null) => void) => {
    setCoverError(null);
    if (coverDraft.kind !== "upload") {
      send(null);
      return;
    }
    const file = coverDraft.file;
    try {
      const asset = await uploadOnce(coverUpload, { file, organization: values.organization }, () =>
        uploadMutation.mutateAsync(
          mediaUploadForm({
            organization: values.organization,
            kind: "event_cover",
            file,
            altText: "",
          }),
        ),
      );
      send(asset.id);
    } catch (error) {
      const { fields, formError } = apiFormErrors(error, ["file", "kind"]);
      setCoverError(fields.file ?? fields.kind ?? formError ?? "That image could not be uploaded.");
    }
  };

  const clubsLoaded = !clubs.isPending && !clubs.isError;
  const noClubs = clubsLoaded && clubs.organizations.length === 0;

  return (
    <div className="max-w-[640px] mx-auto space-y-6">
      <Link
        to="/events"
        className="inline-flex items-center gap-1.5 text-small font-semibold text-muted hover:text-text transition-colors"
      >
        <MoveLeft className="w-4 h-4" aria-hidden="true" />
        <span>Back to Events</span>
      </Link>

      <div className="space-y-2">
        <h1 className="text-title text-text">New event</h1>
        <p className="text-body text-muted">
          Events start as drafts. Publish one from its page when members should see it.
        </p>
      </div>

      {noClubs ? (
        <EmptyState
          icon={<Calendar className="w-6 h-6" aria-hidden="true" />}
          title="No clubs to schedule events for"
          description={
            isStaff
              ? "Create a club first, then schedule its events."
              : "Events are scheduled by the officers of a club."
          }
          action={
            isStaff ? (
              <Link to="/manage/clubs/new">
                <Button variant="primary" size="sm">
                  Create a club
                </Button>
              </Link>
            ) : undefined
          }
        />
      ) : (
        <form ref={formRef} onSubmit={handleSubmit} className="space-y-8">
          <FormErrorSummary
            errors={[...summaryErrors, ...questionSummary]}
            formError={serverErrors.formError ?? undefined}
          />

          <FormSection legend="Basics">
            <FormField
              id="event-organization"
              label="Club"
              hint={
                isStaff
                  ? "Every active club is available to campus staff."
                  : "Only clubs where you are an officer are listed."
              }
              error={
                clubs.isError
                  ? "Could not load your clubs. Reload the page to try again."
                  : messageFor("organization")
              }
            >
              {(a11y) => (
                <select
                  {...a11y}
                  required
                  disabled={clubs.isPending || clubs.isError}
                  value={values.organization}
                  onChange={(e) => update("organization", e.target.value)}
                  className={controlClassName}
                >
                  <option value="" disabled>
                    {clubs.isPending ? "Loading clubs..." : "Choose a club"}
                  </option>
                  {clubs.organizations.map((club) => (
                    <option key={club.id} value={club.id}>
                      {club.name}
                    </option>
                  ))}
                </select>
              )}
            </FormField>

            <FormField id="event-title" label="Title" error={messageFor("title")}>
              {(a11y) => (
                <input
                  {...a11y}
                  type="text"
                  required
                  maxLength={255}
                  value={values.title}
                  onChange={(e) => update("title", e.target.value)}
                  placeholder="Autonomous rover showcase"
                  className={controlClassName}
                />
              )}
            </FormField>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
              <FormField id="event-category" label="Category" error={messageFor("category")}>
                {(a11y) => (
                  <select
                    {...a11y}
                    value={values.category}
                    onChange={(e) => update("category", e.target.value as EventCategory)}
                    className={controlClassName}
                  >
                    {CATEGORY_OPTIONS.map((value) => (
                      <option key={value} value={value}>
                        {EVENT_CATEGORY_LABELS[value]}
                      </option>
                    ))}
                  </select>
                )}
              </FormField>

              <FormField id="event-audience" label="Who can attend" error={messageFor("audience")}>
                {(a11y) => (
                  <select
                    {...a11y}
                    value={values.audience}
                    onChange={(e) => update("audience", e.target.value as EventAudience)}
                    className={controlClassName}
                  >
                    {AUDIENCE_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                )}
              </FormField>
            </div>

            <FormField
              id="event-description"
              label="Description"
              optional
              error={messageFor("description")}
            >
              {(a11y) => (
                <textarea
                  {...a11y}
                  rows={4}
                  value={values.description}
                  onChange={(e) => update("description", e.target.value)}
                  placeholder="Agenda, what to bring and who should attend"
                  className={`${controlClassName} resize-y`}
                />
              )}
            </FormField>
          </FormSection>

          <FormSection legend="Schedule">
            <FormField
              id="event-timezone"
              label="Time zone"
              hint="Start and end times are read in this zone, and attendees see them in it."
              error={messageFor("timezone")}
            >
              {(a11y) => (
                <select
                  {...a11y}
                  value={values.timezone}
                  onChange={(e) => update("timezone", e.target.value)}
                  className={controlClassName}
                >
                  {zones.map((zone) => (
                    <option key={zone} value={zone}>
                      {zone.replace(/_/g, " ")}
                    </option>
                  ))}
                </select>
              )}
            </FormField>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
              <FormField id="event-starts" label="Starts" error={messageFor("starts_at")}>
                {(a11y) => (
                  <input
                    {...a11y}
                    type="datetime-local"
                    required
                    value={values.starts_at}
                    onChange={(e) => update("starts_at", e.target.value)}
                    className={controlClassName}
                  />
                )}
              </FormField>

              <FormField id="event-ends" label="Ends" error={messageFor("ends_at")}>
                {(a11y) => (
                  <input
                    {...a11y}
                    type="datetime-local"
                    required
                    value={values.ends_at}
                    onChange={(e) => update("ends_at", e.target.value)}
                    className={controlClassName}
                  />
                )}
              </FormField>
            </div>

            <FormField id="event-location" label="Location" optional error={messageFor("location")}>
              {(a11y) => (
                <input
                  {...a11y}
                  type="text"
                  maxLength={255}
                  value={values.location}
                  onChange={(e) => update("location", e.target.value)}
                  placeholder="Engineering Quad Lab 101"
                  className={controlClassName}
                />
              )}
            </FormField>
          </FormSection>

          <FormSection legend="Cover image">
            <ClubImageField
              imageKind="event_cover"
              label="Image"
              showHeading={false}
              hint="Shown at the top of the event page and as a small image in event lists. Optional."
              savedUrl={null}
              savedAlt=""
              altPlaceholder=""
              askAlt={false}
              pendingNote="It is uploaded when you create the event."
              value={coverDraft}
              onChange={(next) => {
                setCoverDraft(next);
                setCoverError(null);
              }}
              error={coverError ?? undefined}
              disabled={isSubmitting}
            />
          </FormSection>

          <FormSection legend="Repeats">
            <FormField
              id="event-repeat"
              label="Repeats"
              hint="Each date is saved as a draft. Publish them all from any date."
              error={messageFor("repeat")}
            >
              {(a11y) => (
                <select
                  {...a11y}
                  value={values.repeat}
                  onChange={(e) => update("repeat", e.target.value as RepeatFrequency)}
                  className={controlClassName}
                >
                  {REPEAT_FREQUENCIES.map((frequency) => (
                    <option key={frequency} value={frequency}>
                      {repeatLabel(frequency, values.starts_at.slice(0, 10))}
                    </option>
                  ))}
                </select>
              )}
            </FormField>

            {values.repeat !== "none" && (
              <fieldset className="min-w-0 space-y-3 border-0 p-0">
                <legend className="mb-2 text-body font-semibold text-text">Ends</legend>
                <div className="space-y-1">
                  {REPEAT_END_OPTIONS.map((option) => (
                    <label
                      key={option.value}
                      className="flex min-h-11 cursor-pointer items-center gap-3 rounded-control px-1 py-2"
                    >
                      <input
                        type="radio"
                        name="event-repeat-end"
                        value={option.value}
                        checked={values.repeatEnd === option.value}
                        onChange={() => update("repeatEnd", option.value)}
                        className="size-4 shrink-0 accent-primary"
                      />
                      <span className="text-body text-text">{option.label}</span>
                    </label>
                  ))}
                </div>
                {values.repeatEnd === "count" ? (
                  <FormField
                    id="event-repeat-count"
                    label="Number of times"
                    hint={`From 1 to ${MAX_REPEAT_COUNT}, including the first.`}
                    error={messageFor("repeatCount")}
                  >
                    {(a11y) => (
                      <input
                        {...a11y}
                        type="number"
                        min={1}
                        max={MAX_REPEAT_COUNT}
                        step={1}
                        inputMode="numeric"
                        value={values.repeatCount}
                        onChange={(e) => update("repeatCount", e.target.value)}
                        className={controlClassName}
                      />
                    )}
                  </FormField>
                ) : (
                  <FormField
                    id="event-repeat-until"
                    label="Last date"
                    error={messageFor("repeatUntil")}
                  >
                    {(a11y) => (
                      <input
                        {...a11y}
                        type="date"
                        value={values.repeatUntil}
                        onChange={(e) => update("repeatUntil", e.target.value)}
                        className={controlClassName}
                      />
                    )}
                  </FormField>
                )}
              </fieldset>
            )}
          </FormSection>

          <FormSection legend="Capacity">
            <FormField
              id="event-capacity"
              label="Capacity"
              optional
              hint="Leave blank for no limit."
              error={messageFor("capacity")}
            >
              {(a11y) => (
                <input
                  {...a11y}
                  type="number"
                  min={1}
                  step={1}
                  inputMode="numeric"
                  value={values.capacity}
                  onChange={(e) => update("capacity", e.target.value)}
                  className={controlClassName}
                />
              )}
            </FormField>

            {values.capacity.trim() !== "" && (
              <fieldset className="min-w-0 space-y-3 border-0 p-0">
                <legend className="mb-2 text-body font-semibold text-text">
                  When the event is full
                </legend>
                <div className="space-y-1">
                  {WAITLIST_OPTIONS.map((option) => (
                    <label
                      key={option.value}
                      className="flex min-h-11 cursor-pointer items-start gap-3 rounded-control px-1 py-2"
                    >
                      <input
                        type="radio"
                        name="event-waitlist"
                        value={option.value}
                        checked={values.waitlist === option.value}
                        onChange={() => update("waitlist", option.value)}
                        className="mt-1 size-4 shrink-0 accent-primary"
                      />
                      <span className="min-w-0 space-y-0.5">
                        <span className="block text-body text-text">{option.label}</span>
                        <span className="block text-small text-muted">{option.hint}</span>
                      </span>
                    </label>
                  ))}
                </div>
                {values.waitlist === "offer" && (
                  <FormField
                    id="event-offer-hours"
                    label="Hours to claim the spot"
                    hint={`Between 1 and ${MAX_OFFER_HOURS} hours.`}
                    error={messageFor("offer_hours")}
                  >
                    {(a11y) => (
                      <input
                        {...a11y}
                        type="number"
                        min={1}
                        max={MAX_OFFER_HOURS}
                        step={1}
                        inputMode="numeric"
                        value={values.offer_hours}
                        onChange={(e) => update("offer_hours", e.target.value)}
                        className={controlClassName}
                      />
                    )}
                  </FormField>
                )}
              </fieldset>
            )}
          </FormSection>

          <FormSection legend="Questions for attendees">
            {values.repeat !== "none" ? (
              <p className="text-body text-muted">
                Questions are not available for repeating events yet.
              </p>
            ) : (
              <>
                <p className="text-body text-muted">
                  Attendees answer these before they RSVP. Leave this empty for no questions.
                </p>
                {questionRows.map(({ row, number, errors }) => (
                  <QuestionEditor
                    key={row.id}
                    row={row}
                    number={number}
                    errors={errors}
                    onChange={(change) => changeQuestion(row.id, change)}
                    onRemove={() => removeQuestion(row.id)}
                  />
                ))}
                <div className="flex flex-wrap items-center gap-3">
                  <Button
                    type="button"
                    variant="outline"
                    onClick={addQuestion}
                    disabled={questions.length >= MAX_QUESTIONS}
                  >
                    Add question
                  </Button>
                  {questions.length >= MAX_QUESTIONS && (
                    <p className="text-small text-muted">
                      An event can have up to {MAX_QUESTIONS} questions.
                    </p>
                  )}
                </div>
              </>
            )}
          </FormSection>

          <FormFooter note="Saved as a draft until you publish it.">
            <Button type="button" variant="secondary" onClick={() => navigate("/events")}>
              Cancel
            </Button>
            <Button
              type="submit"
              variant="primary"
              isLoading={isSubmitting}
              disabled={clubs.isPending || clubs.isError}
            >
              Create event
            </Button>
          </FormFooter>
        </form>
      )}
    </div>
  );
};
