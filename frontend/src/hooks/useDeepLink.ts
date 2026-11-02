/**
 * React Query hooks for the LTI Deep Linking picker: session metadata, candidate search and the
 * response submission that hands the selection back to the LMS.
 */

import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { DeepLinkRespondRequest, DeepLinkRespondResponse, DeepLinkSession } from "../types";

/** Candidate kinds the picker switches between. */
export type DeepLinkCandidateType = "org" | "event";

/**
 * Loads the deep link session the picker is running for. The API answers 404 once the session
 * expires, is consumed, or belongs to someone else, so the picker shows its expired state.
 *
 * @param sessionId - Deep link session UUID from the route.
 * @returns Query for the session context, `accept_multiple` flag and expiry.
 */
export function useDeepLinkSession(sessionId?: string | null) {
  return useQuery<DeepLinkSession>({
    queryKey: ["deepLink", "session", sessionId],
    queryFn: () => api.deepLinks.get(sessionId ?? ""),
    enabled: Boolean(sessionId),
    retry: false,
    staleTime: 1000 * 30,
  });
}

/**
 * Paginated search over clubs or events the viewer can see, for the picker list.
 *
 * @param sessionId - Deep link session UUID.
 * @param type - Whether to list clubs (`org`) or events.
 * @param search - Trimmed search text; empty means no filter.
 * @returns Infinite query over candidate pages.
 */
export function useDeepLinkCandidates(
  sessionId: string | null | undefined,
  type: DeepLinkCandidateType,
  search: string,
) {
  return useInfiniteQuery({
    queryKey: ["deepLink", sessionId, "candidates", type, search],
    queryFn: ({ pageParam }) =>
      api.deepLinks.candidates(sessionId ?? "", {
        type,
        search: search || undefined,
        page: pageParam,
      }),
    initialPageParam: 1,
    getNextPageParam: (last, pages) => (last.next ? pages.length + 1 : undefined),
    enabled: Boolean(sessionId),
    retry: false,
    staleTime: 1000 * 30,
  });
}

/**
 * Submits the picker selection. On success the caller navigates the top-level window to the
 * returned `return_url`, which auto-posts the signed response to the LMS.
 *
 * @param sessionId - Deep link session UUID.
 * @returns Mutation that resolves to the return URL and signed JWT.
 */
export function useRespondDeepLink(sessionId: string) {
  return useMutation<DeepLinkRespondResponse, Error, DeepLinkRespondRequest>({
    mutationFn: (data) => api.deepLinks.respond(sessionId, data),
    retry: false,
  });
}
