/**
 * The student's feedback on an event that has ended, shown only to people who checked in. The
 * form takes one rating and an optional comment. Before sending, it says what officers and campus
 * staff can see.
 */

import { Check } from "lucide-react";
import type React from "react";
import { type RefObject, useEffect, useId, useRef, useState } from "react";
import { useEventFeedback, useSaveEventFeedback } from "../../hooks/useEventFeedback";
import { requestErrorMessage } from "../../lib/api";
import { formatEventDayHeading } from "../../lib/eventTime";
import {
  FEEDBACK_RATINGS,
  type FeedbackRating,
  isFeedbackRating,
  ratingLabel,
  ratingOptionText,
} from "../../lib/feedback";
import { Button } from "../common/Button";

/** The longest comment the server keeps, in characters. */
const COMMENT_MAX = 500;

/** Where keyboard focus goes after the prompt changes state. */
type FocusTarget = "thanks" | "rating";

/** Props for {@link EventFeedbackPrompt}. */
export interface EventFeedbackPromptProps {
  /** UUID of the event the student may rate. */
  eventId: string;
  /** The event's IANA time zone, used to name the day the rating window closes. */
  timeZone?: string | null;
}

/**
 * Feedback on an ended event, for a student who checked in. It renders nothing while it loads, on
 * error, or when the window has closed without a rating. After a save, focus moves to the
 * confirmation; after "Change my rating", focus moves to the first rating choice.
 *
 * @param props - The event to rate and its time zone.
 * @returns The feedback section, or null.
 */
export function EventFeedbackPrompt({
  eventId,
  timeZone,
}: EventFeedbackPromptProps): React.JSX.Element | null {
  const headingId = useId();
  const { data, isError } = useEventFeedback(eventId);
  const [isEditing, setIsEditing] = useState(false);
  const [focusTarget, setFocusTarget] = useState<FocusTarget | null>(null);
  const thanksRef = useRef<HTMLParagraphElement>(null);
  const firstRatingRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (focusTarget === null) return;
    if (focusTarget === "thanks") thanksRef.current?.focus();
    if (focusTarget === "rating") firstRatingRef.current?.focus();
    setFocusTarget(null);
  }, [focusTarget]);

  if (isError || !data) return null;

  const rating = data.rating !== null && isFeedbackRating(data.rating) ? data.rating : null;
  if (!data.can_give) {
    if (rating === null) return null;
    return (
      <section aria-labelledby={headingId} className="min-w-0 space-y-2">
        <h2 id={headingId} className="text-heading text-text">
          How was it?
        </h2>
        <p className="text-body text-text">
          You rated this {rating} · {ratingLabel(rating)}.
        </p>
      </section>
    );
  }

  const showThanks = rating !== null && !isEditing;
  const closesOn = formatEventDayHeading(data.closes_at, timeZone);
  return (
    <section aria-labelledby={headingId} className="min-w-0">
      <h2 id={headingId} className="text-heading text-text">
        How was it?
      </h2>
      <p className="mt-1 text-small text-muted">You can rate this event until {closesOn}.</p>
      {/* Always mounted, so a change to its text is announced. It has no margin while empty. */}
      <div role="status" className="mt-3 empty:mt-0">
        {showThanks && (
          <p
            ref={thanksRef}
            tabIndex={-1}
            className="flex items-center gap-2 text-body text-text focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
          >
            <Check aria-hidden="true" className="size-5 shrink-0 text-success" />
            <span>Thanks. Your feedback was sent.</span>
          </p>
        )}
      </div>
      {showThanks ? (
        <div className="mt-3">
          <Button
            type="button"
            variant="tertiary"
            onClick={() => {
              setIsEditing(true);
              setFocusTarget("rating");
            }}
          >
            Change my rating
          </Button>
        </div>
      ) : (
        <div className="mt-3">
          <FeedbackForm
            eventId={eventId}
            initialRating={rating}
            initialComment={data.comment}
            firstRatingRef={firstRatingRef}
            onSaved={() => {
              setIsEditing(false);
              setFocusTarget("thanks");
            }}
          />
        </div>
      )}
    </section>
  );
}

/** Props for {@link FeedbackForm}. */
interface FeedbackFormProps {
  /** UUID of the event being rated. */
  eventId: string;
  /** The student's current rating, or null when they have not rated. */
  initialRating: FeedbackRating | null;
  /** The student's current comment, or an empty string. */
  initialComment: string;
  /** Attached to the first rating choice, so focus can move there. */
  firstRatingRef: RefObject<HTMLInputElement | null>;
  /** Called after the server has stored the feedback. */
  onSaved: () => void;
}

/**
 * The rating choices, the optional comment and the send action. The send button stays off until a
 * rating is chosen. While a rating is chosen but not yet sent, the text "Not sent yet" sits beside
 * the button.
 *
 * @param props - The event, the current answer, the first-choice ref and the save callback.
 * @returns The feedback form.
 */
function FeedbackForm({
  eventId,
  initialRating,
  initialComment,
  firstRatingRef,
  onSaved,
}: FeedbackFormProps): React.JSX.Element {
  const groupName = useId();
  const commentId = useId();
  const countId = useId();
  const [rating, setRating] = useState<FeedbackRating | null>(initialRating);
  const [comment, setComment] = useState(initialComment);
  const save = useSaveEventFeedback(eventId);
  const isUnsent = rating !== null && rating !== initialRating;

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (rating === null) return;
    save.mutate({ rating, comment: comment.trim() }, { onSuccess: onSaved });
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <fieldset className="min-w-0 space-y-2 border-0 p-0">
        <legend className="mb-2 text-body text-text">Your rating</legend>
        <div className="flex flex-wrap gap-2">
          {FEEDBACK_RATINGS.map((value, index) => (
            <label
              key={value}
              className="inline-flex min-h-11 cursor-pointer items-center rounded-control border border-control bg-surface px-3 text-body text-text has-checked:border-primary has-checked:bg-surface-tint has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-focus"
            >
              <input
                ref={index === 0 ? firstRatingRef : undefined}
                type="radio"
                name={groupName}
                value={value}
                checked={rating === value}
                onChange={() => setRating(value)}
                className="sr-only"
              />
              {ratingOptionText(value)}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="space-y-1">
        <label htmlFor={commentId} className="block text-body text-text">
          Anything the club should know? (optional)
        </label>
        <textarea
          id={commentId}
          value={comment}
          maxLength={COMMENT_MAX}
          rows={3}
          aria-describedby={countId}
          onChange={(event) => setComment(event.target.value)}
          className="w-full rounded-control border border-control bg-surface px-3 py-2 text-body text-text focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
        />
        <p id={countId} className="text-small text-muted">
          {comment.length} of {COMMENT_MAX} characters
        </p>
      </div>
      <p className="text-small text-muted">
        Club officers see your answer without your name, but campus staff can see who sent it. If
        only a few people answer, officers may be able to guess.
      </p>
      {save.isError && (
        <p role="alert" className="text-small text-danger">
          {requestErrorMessage(save.error, "Your feedback did not send. Try again.")}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="submit"
          variant="primary"
          isLoading={save.isPending}
          disabled={rating === null}
        >
          Send feedback
        </Button>
        {isUnsent && <p className="text-small text-muted">Not sent yet</p>}
      </div>
    </form>
  );
}
