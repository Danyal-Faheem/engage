/**
 * React Query hooks for the per-kind notification channel preferences on My settings.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { NotificationPreferenceChange, NotificationPreferencesResponse } from "../types";

/** Query key for the preferences table. */
const PREFERENCES_KEY = ["notification-preferences"] as const;

/**
 * The learner's notification preference table.
 *
 * @returns Query for every notification kind with its effective channels.
 */
export function useNotificationPreferences() {
  return useQuery<NotificationPreferencesResponse>({
    queryKey: PREFERENCES_KEY,
    queryFn: () => api.notifications.preferences.get(),
    staleTime: 1000 * 60 * 5,
  });
}

/**
 * Saves one channel change. The returned table replaces the cached one, so the switches show
 * what the server stored.
 *
 * @returns Mutation that takes a single kind's change.
 */
export function useUpdateNotificationPreference() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (change: NotificationPreferenceChange) =>
      api.notifications.preferences.update([change]),
    onSuccess: (updated) => {
      queryClient.setQueryData(PREFERENCES_KEY, updated);
    },
  });
}
