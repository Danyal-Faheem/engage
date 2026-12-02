/**
 * The student's feedback on an event that has ended, shown only to people who checked in. The
 * form takes one rating and an optional comment. Officers see the results without names.
 */

import { Check } from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { useEventFeedback, useSaveEventFeedback } from "../../hooks/useEventFeedback";
import { requestErrorMessage } from "../../lib/api";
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

/** Props for {@link EventFeedbackPrompt}. */
export interface EventFeedbackPromptProps {
  /** UUID of the event the student may rate. */
  eventId: string;
}

/**
 * Feedback on an ended event, for a student who checked in. It renders nothing while it loads, on
 * error, or when the window has closed without a rating.
 *
 * @param props - The event to rate.
 * @returns The feedback section, or null.
 */
export function EventFeedbackPrompt({
  eventId,
}: EventFeedbackPromptProps): React.JSX.Element | null {
  const headingId = useId();
  const { data, isError } = useEventFeedback(eventId);
  const [isEditing, setIsEditing] = useState(false);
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

  return (
    <section aria-labelledby={headingId} className="min-w-0 space-y-3">
      <h2 id={headingId} className="text-heading text-text">
        How was it?
      </h2>
      {rating !== null && !isEditing ? (
        <FeedbackThanks onChange={() => setIsEditing(true)} />
      ) : (
        <FeedbackForm
          eventId={eventId}
          initialRating={rating}
          initialComment={data.comment}
          onSaved={() => setIsEditing(false)}
        />
      )}
    </section>
  );
}

/** Props for {@link FeedbackThanks}. */
interface FeedbackThanksProps {
  /** Opens the form again so the student can change their rating. */
  onChange: () => void;
}

/**
 * The confirmation after feedback is sent, with a way to change it while the window is open.
 *
 * @param props - The change handler.
 * @returns The confirmation line and the change action.
 */
function FeedbackThanks({ onChange }: FeedbackThanksProps): React.JSX.Element {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <p role="status" className="flex items-center gap-2 text-body text-text">
        <Check aria-hidden="true" className="size-5 shrink-0 text-success" />
        <span>Thanks. Your feedback was sent.</span>
      </p>
      <Button type="button" variant="tertiary" onClick={onChange}>
        Change it
      </Button>
    </div>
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
  /** Called after the server has stored the feedback. */
  onSaved: () => void;
}

/**
 * The rating choices, the optional comment and the send action. The send button stays off until a
 * rating is chosen.
 *
 * @param props - The event, the current answer and the save callback.
 * @returns The feedback form.
 */
function FeedbackForm({
  eventId,
  initialRating,
  initialComment,
  onSaved,
}: FeedbackFormProps): React.JSX.Element {
  const groupName = useId();
  const commentId = useId();
  const countId = useId();
  const [rating, setRating] = useState<FeedbackRating | null>(initialRating);
  const [comment, setComment] = useState(initialComment);
  const save = useSaveEventFeedback(eventId);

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
          {FEEDBACK_RATINGS.map((value) => (
            <label
              key={value}
              className="inline-flex min-h-11 cursor-pointer items-center rounded-control border border-control bg-surface px-3 text-body text-text has-checked:border-primary has-checked:bg-surface-tint has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-focus"
            >
              <input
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
      <p className="text-small text-muted">Officers see ratings and comments without names.</p>
      {save.isError && (
        <p role="alert" className="text-small text-danger">
          {requestErrorMessage(save.error, "Your feedback did not send. Try again.")}
        </p>
      )}
      <Button type="submit" variant="primary" isLoading={save.isPending} disabled={rating === null}>
        Send feedback
      </Button>
    </form>
  );
}
