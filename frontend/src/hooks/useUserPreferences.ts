/**
 * React Query hooks for the learner's privacy preferences and course signal sharing.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { UserPreferences } from "../types";

/**
 * Current privacy and signal-sharing preferences.
 *
 * @returns Query for the learner's preferences.
 */
export function useUserPreferences() {
  return useQuery<UserPreferences>({
    queryKey: ["preferences"],
    queryFn: () => api.preferences.get(),
    staleTime: 1000 * 60 * 5,
  });
}

/**
 * Updates preferences. Recommendations are refetched afterwards, because opting out removes the
 * learner from other people's peer counts from the next request.
 *
 * @returns Mutation that saves a partial preferences update.
 */
export function useUpdateUserPreferences() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: Partial<UserPreferences>) => api.preferences.update(data),
    onSuccess: (updated) => {
      queryClient.setQueryData(["preferences"], updated);
      queryClient.invalidateQueries({ queryKey: ["recommendations"] });
    },
  });
}
