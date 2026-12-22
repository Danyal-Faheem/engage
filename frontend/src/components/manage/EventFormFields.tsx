/**
 * The field groups of the event form, shared by the create page and the edit page. Each group
 * renders the same controls, with the same ids and labels, wherever it appears, so the error
 * summary and the specs find a field in the same place on both pages.
 */

import type React from "react";
import { useMemo } from "react";
import { type EventFormKey, type EventFormValues, timeZoneOptions } from "../../lib/eventForm";
import { EVENT_CATEGORY_LABELS } from "../../lib/labels";
import { MAX_OFFER_HOURS, type WaitlistChoice } from "../../lib/waitlist";
import type { EventAudience, EventCategory } from "../../types";
import { controlClassName, FormField } from "../common/FormField";

/** Reads the message for one field: a message from the server, or from the page's own checks. */
export type EventFormMessage = (key: EventFormKey) => string | undefined;

/** Sets one field of the event form. */
export type EventFormUpdate = <K extends EventFormKey>(key: K, value: EventFormValues[K]) => void;

/** What every field group needs from the form that renders it. */
export interface EventFieldGroupProps {
  /** The current values. */
  values: EventFormValues;
  /** Sets one field. */
  update: EventFormUpdate;
  /** The message for a field, or undefined when it has none. */
  messageFor: EventFormMessage;
}

/** Props for {@link EventScheduleFields}, which the edit page can lock and annotate. */
export interface EventScheduleFieldsProps extends EventFieldGroupProps {
  /** Locks the time zone, start and end, for an "all events" change that never moves dates. */
  timesDisabled?: boolean;
  /** A note under Starts and Location, such as the notice a time or place change sends. */
  changeHint?: string;
  /** The event's saved time zone, kept in the select even after another zone is picked. */
  savedTimeZone?: string;
}

/** Field key, control id and label for the error summary, in form order. */
export const EVENT_FIELD_LABELS: readonly [EventFormKey, string, string][] = [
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
  ["online_url", "event-online-url", "Online link"],
  ["accessibility_notes", "event-accessibility", "Accessibility"],
  ["capacity", "event-capacity", "Capacity"],
  ["offer_hours", "event-offer-hours", "Hours to claim the spot"],
];

/** Fields the server may reject with a message for the field itself. */
export const EVENT_FORM_FIELDS: readonly string[] = [
  "organization",
  "title",
  "description",
  "category",
  "audience",
  "timezone",
  "starts_at",
  "ends_at",
  "location",
  "online_url",
  "accessibility_notes",
  "capacity",
  "offer_hours",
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

/**
 * The title, category, audience and description of an event.
 *
 * @param props - The form's values, its update function and its messages.
 * @returns The fields, for the page's Basics section.
 */
export const EventBasicsFields: React.FC<EventFieldGroupProps> = ({
  values,
  update,
  messageFor,
}) => (
  <>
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

    <label className="flex min-h-11 cursor-pointer items-start gap-3">
      <input
        type="checkbox"
        checked={values.free_food}
        onChange={(e) => update("free_food", e.target.checked)}
        className="mt-1 size-4 shrink-0 accent-primary"
      />
      <span className="min-w-0 space-y-0.5">
        <span className="block text-body text-text">Free food</span>
        <span className="block text-small text-muted">
          Shown on the event, and students can find it with the Free food filter.
        </span>
      </span>
    </label>
  </>
);

/**
 * The time zone, start, end and location of an event.
 *
 * @param props - The form's values, its update function and its messages.
 * @returns The fields, for the page's Schedule section.
 */
export const EventScheduleFields: React.FC<EventScheduleFieldsProps> = ({
  values,
  update,
  messageFor,
  timesDisabled = false,
  changeHint,
  savedTimeZone,
}) => {
  // The saved zone and the current choice both stay in the list, even when the runtime lacks them.
  const zones = useMemo(
    () => timeZoneOptions(savedTimeZone ?? "", values.timezone),
    [savedTimeZone, values.timezone],
  );
  return (
    <>
      <FormField
        id="event-timezone"
        label="Time zone"
        hint="Start and end times are read in this zone, and attendees see them in it."
        error={messageFor("timezone")}
      >
        {(a11y) => (
          <select
            {...a11y}
            disabled={timesDisabled}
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
        <FormField
          id="event-starts"
          label="Starts"
          hint={changeHint}
          error={messageFor("starts_at")}
        >
          {(a11y) => (
            <input
              {...a11y}
              type="datetime-local"
              required
              disabled={timesDisabled}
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
              disabled={timesDisabled}
              value={values.ends_at}
              onChange={(e) => update("ends_at", e.target.value)}
              className={controlClassName}
            />
          )}
        </FormField>
      </div>

      <FormField
        id="event-location"
        label="Location"
        optional
        hint={changeHint}
        error={messageFor("location")}
      >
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
    </>
  );
};

/** Props for {@link EventAccessFields}. */
export interface EventAccessFieldsProps extends EventFieldGroupProps {
  /** A note under the Online link, such as the RSVP notice a new link sends. */
  changeHint?: string;
}

/** The Online link's hint. The link is shown only to people who RSVP, and must be https. */
const ONLINE_LINK_HINT =
  "Only people who RSVP see this link. Use a link that starts with https://.";

/**
 * How people get to an event online, and how it is set up for access: the join link and the notes
 * on access. Both are optional and go under their own "Getting there" section.
 *
 * @param props - The form's values, its update function, its messages and the link's change note.
 * @returns The fields, for the page's Getting there section.
 */
export const EventAccessFields: React.FC<EventAccessFieldsProps> = ({
  values,
  update,
  messageFor,
  changeHint,
}) => (
  <>
    <FormField
      id="event-online-url"
      label="Online link"
      optional
      hint={changeHint ? `${ONLINE_LINK_HINT} ${changeHint}` : ONLINE_LINK_HINT}
      error={messageFor("online_url")}
    >
      {(a11y) => (
        <input
          {...a11y}
          type="url"
          maxLength={500}
          value={values.online_url}
          onChange={(e) => update("online_url", e.target.value)}
          placeholder="https://meet.example.org/event"
          className={controlClassName}
        />
      )}
    </FormField>

    <FormField
      id="event-accessibility"
      label="Accessibility"
      optional
      hint="For example: step-free entrance, live captions, a quiet space. Say how to ask for other adjustments."
      error={messageFor("accessibility_notes")}
    >
      {(a11y) => (
        <textarea
          {...a11y}
          rows={4}
          maxLength={1000}
          value={values.accessibility_notes}
          onChange={(e) => update("accessibility_notes", e.target.value)}
          className={`${controlClassName} resize-y`}
        />
      )}
    </FormField>
  </>
);

/**
 * The capacity of an event, and, once it has one, what happens when it is full.
 *
 * @param props - The form's values, its update function and its messages.
 * @returns The fields, for the page's Spots and waitlist section.
 */
export const EventCapacityFields: React.FC<EventFieldGroupProps> = ({
  values,
  update,
  messageFor,
}) => (
  <>
    <FormField
      id="event-capacity"
      label="Capacity"
      optional
      hint="Leave blank for no limit."
      error={messageFor("capacity")}
    >
      {(a11y) => (
        // A text box keeps what was typed, so the app can refuse "5e" or "0" itself: a number box
        // reads an unreadable entry as blank, which would save as no limit.
        <input
          {...a11y}
          type="text"
          inputMode="numeric"
          value={values.capacity}
          onChange={(e) => update("capacity", e.target.value)}
          className={controlClassName}
        />
      )}
    </FormField>

    {values.capacity.trim() !== "" && (
      <fieldset className="min-w-0 space-y-3 border-0 p-0">
        <legend className="mb-2 text-body font-semibold text-text">When the event is full</legend>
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
  </>
);
