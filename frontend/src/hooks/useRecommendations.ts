/**
 * React Query hook for course-peer club recommendations.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { Recommendation } from "../types";

/**
 * Clubs that people in the viewer's courses have joined, bucketed so that small counts never show.
 *
 * @returns Query for the recommendation list; empty when no bucket reaches the threshold.
 */
export function useRecommendations() {
  return useQuery<Recommendation[]>({
    queryKey: ["recommendations"],
    queryFn: () => api.recommendations.list(),
    staleTime: 1000 * 60 * 5,
  });
}
