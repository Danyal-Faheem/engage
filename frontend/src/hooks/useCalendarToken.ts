/**
 * React Query hook for rotating user external calendar feed tokens.
 */

import { useMutation } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { CalendarTokenResponse } from "../types";

/**
 * Mutation hook to rotate the external calendar subscription token.
 */
export function useRotateCalendarToken() {
  return useMutation<CalendarTokenResponse>({
    mutationFn: () => api.calendar.rotateToken(),
  });
}
