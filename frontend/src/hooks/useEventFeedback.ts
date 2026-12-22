/**
 * React Query hooks for event feedback: a student's own rating, saving it, and the officer summary.
 * A save writes the server's answer into the cache, so the form shows what was stored without a
 * refetch.
 */

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { FeedbackRating } from "../lib/feedback";
import type { EventFeedbackState, EventFeedbackSummary } from "../types";

/**
 * React Query key for one student's feedback on one event.
 *
 * @param eventId - Event UUID.
 * @returns The cache key.
 */
export function eventFeedbackKey(eventId: string) {
  return ["events", "feedback", eventId] as const;
}

/**
 * React Query key for the officer summary of one event.
 *
 * @param eventId - Event UUID.
 * @returns The cache key.
 */
export function eventFeedbackSummaryKey(eventId: string) {
  return ["events", "feedback-summary", eventId] as const;
}

/**
 * Stores the server's feedback state in the cache, so the form shows what was saved.
 *
 * @param queryClient - The client that holds the cache.
 * @param eventId - Event UUID.
 * @param state - The state the server returned from a save.
 */
export function storeEventFeedback(
  queryClient: QueryClient,
  eventId: string,
  state: EventFeedbackState,
): void {
  queryClient.setQueryData<EventFeedbackState>(eventFeedbackKey(eventId), state);
}

/**
 * Reads the signed-in student's feedback on an event.
 *
 * @param eventId - Event UUID.
 * @returns Query for whether the student can still send feedback, and what they sent.
 */
export function useEventFeedback(eventId: string) {
  return useQuery<EventFeedbackState>({
    queryKey: eventFeedbackKey(eventId),
    queryFn: () => api.events.feedback(eventId),
  });
}

/**
 * Sends or changes the student's rating and comment. On success the server's state replaces the
 * cached state.
 *
 * @param eventId - Event UUID.
 * @returns Mutation that takes a rating and a comment.
 */
export function useSaveEventFeedback(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation<EventFeedbackState, Error, { rating: FeedbackRating; comment: string }>({
    mutationFn: (input) => api.events.saveFeedback(eventId, input),
    onSuccess: (state) => storeEventFeedback(queryClient, eventId, state),
  });
}

/**
 * Reads the feedback summary, which names nobody. Only call it for an officer or staff member who
 * runs the event, once it has ended. Anyone else gets a 403, and an earlier call gets a 400.
 *
 * @param eventId - Event UUID.
 * @returns Query for the summary.
 */
export function useEventFeedbackSummary(eventId: string) {
  return useQuery<EventFeedbackSummary>({
    queryKey: eventFeedbackSummaryKey(eventId),
    queryFn: () => api.events.feedbackSummary(eventId),
  });
}
