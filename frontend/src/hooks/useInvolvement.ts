/**
 * React Query hook for the student's personal involvement portfolio.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { MyInvolvementData } from "../types";

/**
 * Options for the involvement query.
 */
export interface UseInvolvementOptions {
  /** Set to false to skip the request, for example for anonymous visitors. Defaults to true. */
  enabled?: boolean;
}

/**
 * Hook for retrieving the current user's aggregated student involvement portfolio.
 *
 * @param options - Query options; pass `enabled: false` to skip the request.
 */
export function useInvolvement(options: UseInvolvementOptions = {}) {
  return useQuery<MyInvolvementData>({
    queryKey: ["involvement"],
    queryFn: () => api.involvement.get(),
    staleTime: 1000 * 60,
    enabled: options.enabled ?? true,
  });
}
