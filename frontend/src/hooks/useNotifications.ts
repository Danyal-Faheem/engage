/**
 * React Query hooks for the in-app notification inbox and the header bell.
 *
 * The bell polls the unread count every minute and refetches when the window regains focus.
 * There are no websockets, so a new notification shows within a minute or when the learner
 * comes back to the tab.
 */

import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { AppNotification } from "../types";

/** How often the bell checks for new notifications, in milliseconds. */
export const NOTIFICATION_POLL_INTERVAL_MS = 60_000;

/** Notifications split by whether they were created on the current local calendar day. */
export interface NotificationGroups {
  /** Created today, in the learner's time zone. */
  today: AppNotification[];
  /** Created before today. */
  earlier: AppNotification[];
}

/**
 * Text shown beside the bell. Zero shows nothing, so the bell is just an icon.
 *
 * @param count - Number of unread notifications.
 * @returns "1 new", "3 new", or an empty string when there are none.
 */
export function unreadLabel(count: number): string {
  return count > 0 ? `${count} new` : "";
}

/**
 * Splits notifications into Today and Earlier, using the learner's local calendar day.
 *
 * @param items - Notifications in the order the server returned them (newest first).
 * @param now - The reference time, normally the current time.
 * @returns The two groups, each keeping the input order.
 */
export function groupNotificationsByDay(
  items: readonly AppNotification[],
  now: Date,
): NotificationGroups {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const groups: NotificationGroups = { today: [], earlier: [] };
  for (const item of items) {
    const created = new Date(item.created_at).getTime();
    if (created >= startOfToday) {
      groups.today.push(item);
    } else {
      groups.earlier.push(item);
    }
  }
  return groups;
}

/**
 * Query options for the unread count the bell shows. Polls and refetches on focus.
 *
 * @returns React Query options that resolve to the number of unread notifications.
 */
export function unreadCountQueryOptions() {
  return queryOptions({
    queryKey: ["notifications", "unread-count"] as const,
    queryFn: async (): Promise<number> => {
      const page = await api.notifications.list({ unreadOnly: true });
      return page.count;
    },
    refetchInterval: NOTIFICATION_POLL_INTERVAL_MS,
    refetchOnWindowFocus: true,
  });
}

/**
 * Unread notification count for the header bell.
 *
 * @returns Query whose data is the unread count.
 */
export function useUnreadNotificationCount() {
  return useQuery(unreadCountQueryOptions());
}

/**
 * The full inbox, newest first. Fetched only while the inbox is open.
 *
 * @param enabled - Set to true while the inbox is open.
 * @returns Query for the first page of notifications.
 */
export function useNotificationList(enabled: boolean) {
  return useQuery({
    queryKey: ["notifications", "list"],
    queryFn: () => api.notifications.list(),
    enabled,
    refetchOnWindowFocus: true,
  });
}

/**
 * Marks notifications as read, by id or all of them. Every notifications query is refreshed
 * afterwards, so the bell count and the inbox agree.
 *
 * @returns Mutation that takes the ids to mark, or "all".
 */
export function useMarkNotificationsRead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (target: { ids: string[] } | "all") => api.notifications.markRead(target),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["notifications"] }),
  });
}
