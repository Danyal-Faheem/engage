/**
 * React Query hook for the academic terms that the report presets read.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { Term } from "../types";

/**
 * Loads the academic terms. Every signed-in user may read them.
 *
 * @returns The query for the term list.
 */
export function useTerms() {
  return useQuery<Term[]>({
    queryKey: ["terms"],
    queryFn: () => api.terms.list(),
    staleTime: 5 * 60 * 1000,
  });
}
