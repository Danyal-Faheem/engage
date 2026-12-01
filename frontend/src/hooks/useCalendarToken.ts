/**
 * React Query hooks for the student's external calendar feed link: read it, create a new one, or
 * turn it off. Mutations write the server's answer into the same cache entry, so the panel shows
 * a link the server has just issued without refetching it.
 */

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { CalendarTokenResponse } from "../types";

/** React Query key for the calendar feed link state. */
export const CALENDAR_TOKEN_QUERY_KEY = ["calendar-token"] as const;

/**
 * Stores a calendar link state in the cache under {@link CALENDAR_TOKEN_QUERY_KEY}.
 *
 * @param queryClient - The client that holds the cache.
 * @param link - The state the server returned from a create or turn-off call.
 */
export function storeCalendarLink(queryClient: QueryClient, link: CalendarTokenResponse): void {
  queryClient.setQueryData<CalendarTokenResponse>(CALENDAR_TOKEN_QUERY_KEY, link);
}

/**
 * Reads the student's calendar feed link.
 *
 * The cache is never stale: only this panel changes the link, and its mutations write the
 * answer into the cache. A background refetch (for example after a reconnect) would otherwise
 * replace a URL the server cannot show again with "no URL" while the student is still using it.
 *
 * @returns Query for the link state. `feed_path` is null when the URL cannot be shown again.
 */
export function useCalendarToken() {
  return useQuery<CalendarTokenResponse>({
    queryKey: CALENDAR_TOKEN_QUERY_KEY,
    queryFn: () => api.calendar.getToken(),
    staleTime: Number.POSITIVE_INFINITY,
  });
}

/**
 * Creates a new calendar feed link. The previous link stops working.
 *
 * @returns Mutation that stores the new link state in the cache on success.
 */
export function useRotateCalendarToken() {
  const queryClient = useQueryClient();
  return useMutation<CalendarTokenResponse>({
    mutationFn: () => api.calendar.rotateToken(),
    onSuccess: (link) => storeCalendarLink(queryClient, link),
  });
}

/**
 * Turns the calendar feed link off without creating a new one.
 *
 * @returns Mutation that stores the inactive link state in the cache on success.
 */
export function useRevokeCalendarToken() {
  const queryClient = useQueryClient();
  return useMutation<CalendarTokenResponse>({
    mutationFn: () => api.calendar.revokeToken(),
    onSuccess: (link) => storeCalendarLink(queryClient, link),
  });
}
