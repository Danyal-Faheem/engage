/**
 * The officer's view of an ended event's feedback: how many people answered and, once five have,
 * the average, the ratings and the comments. Nobody is named, and the comments are not in the order
 * people sent them.
 */

import type React from "react";
import { useId } from "react";
import { useEventFeedbackSummary } from "../../hooks/useEventFeedback";
import { FEEDBACK_RATINGS, ratingLabel, summaryLine } from "../../lib/feedback";

/** Props for {@link EventFeedbackSummary}. */
export interface EventFeedbackSummaryProps {
  /** UUID of the event whose feedback is summarised. Render this only for managers of the event. */
  eventId: string;
}

/**
 * Pairs each comment with a key that stays the same when the list is re-rendered. Identical
 * comments get a running number, so keys stay unique without using the list position.
 *
 * @param comments - The comments from the server, in their served order.
 * @returns Each comment with its key.
 */
function withOccurrenceKeys(comments: string[]): { key: string; text: string }[] {
  const seen = new Map<string, number>();
  return comments.map((text) => {
    const occurrence = (seen.get(text) ?? 0) + 1;
    seen.set(text, occurrence);
    return { key: `${text}#${occurrence}`, text };
  });
}

/**
 * The feedback summary card in an officer's aside. It renders nothing while loading or on error.
 *
 * @param props - The event to summarise.
 * @returns The summary card, or null.
 */
export function EventFeedbackSummary({
  eventId,
}: EventFeedbackSummaryProps): React.JSX.Element | null {
  const headingId = useId();
  const { data } = useEventFeedbackSummary(eventId);
  if (!data) return null;

  const distribution = data.distribution;
  const comments = withOccurrenceKeys(data.comments ?? []);
  const rows = [...FEEDBACK_RATINGS]
    .reverse()
    .map((rating) => ({ rating, count: distribution?.[String(rating)] ?? 0 }));

  return (
    <section
      aria-labelledby={headingId}
      data-density="compact"
      className="min-w-0 space-y-3 rounded-card border border-border p-4"
    >
      <h2 id={headingId} className="text-subheading text-text">
        Feedback
      </h2>
      <p className="text-small text-text">{summaryLine(data)}</p>
      {distribution !== null && (
        <ul aria-label="Ratings, highest first" className="space-y-2">
          {rows.map(({ rating, count }) => (
            <li key={rating} className="space-y-1">
              <p className="text-small text-text">
                {ratingLabel(rating)}: {count}
              </p>
              <div aria-hidden="true" className="h-2 rounded-badge bg-surface-subtle">
                <div
                  className="h-2 rounded-badge bg-primary"
                  style={{ width: `${(count / data.response_count) * 100}%` }}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
      {distribution !== null && (
        <div className="space-y-2">
          <h3 className="text-body font-semibold text-text">Comments</h3>
          {comments.length > 0 ? (
            <ul className="space-y-2">
              {comments.map(({ key, text }) => (
                <li key={key} className="text-small text-text">
                  {text}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-small text-muted">No comments yet.</p>
          )}
        </div>
      )}
    </section>
  );
}
