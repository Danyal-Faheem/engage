/**
 * React Query hook for the student's personal involvement portfolio.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { MyInvolvementData } from "../types";

/**
 * Hook for retrieving the current user's aggregated student involvement portfolio.
 */
export function useInvolvement() {
  return useQuery<MyInvolvementData>({
    queryKey: ["involvement"],
    queryFn: () => api.involvement.get(),
    staleTime: 1000 * 60,
  });
}
