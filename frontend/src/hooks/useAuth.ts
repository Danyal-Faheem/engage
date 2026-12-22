/**
 * Authentication and current session identity hook.
 */

import { queryOptions, type UseQueryResult, useQuery } from "@tanstack/react-query";
import { ApiError, api } from "../lib/api";
import { isEmbeddedInIframe } from "../lib/auth";
import { forgetThisDevice } from "../lib/push";
import { clearOfflineCaches } from "../lib/pwa";
import type { UserContext, UserMe } from "../types";

/**
 * Loads the signed-in user. An anonymous answer (401 or 403) clears this device's offline copies
 * and its push subscription before it resolves, so a shared device never keeps the last learner's
 * data. A network failure keeps them: an offline app must still open.
 *
 * @returns The signed-in user, or null when the session is anonymous.
 * @throws The original error when the request fails for any other reason.
 */
export async function fetchSession(): Promise<UserMe | null> {
  try {
    return await api.auth.getMe();
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      // Both are best effort: a blocked cache must not turn "signed out" into an error state.
      await Promise.allSettled([clearOfflineCaches(), forgetThisDevice()]);
      return null;
    }
    throw err;
  }
}

/**
 * What the session check says. Only a 401 or 403 means `signed-out`. `unreachable` covers every
 * other failure, and a check that is paused before its first answer.
 */
export type SessionStatus = "loading" | "signed-in" | "signed-out" | "unreachable";

/** Query for the signed-in user, shared by every {@link useAuth} caller. */
export const sessionQuery = queryOptions<UserMe | null>({
  queryKey: ["auth", "me"],
  queryFn: fetchSession,
  staleTime: 1000 * 60 * 5,
  // Only a network failure or a 5xx is worth another try. The default delays are 1s, then 2s.
  retry: (failures, error) => failures < 2 && !(error instanceof ApiError && error.status < 500),
  // The default mode pauses an offline query, and then "Try again" would do nothing.
  networkMode: "always",
  refetchOnReconnect: true,
  // The header mounts with the unreachable screen. It must not start the failed check again.
  retryOnMount: false,
});

/**
 * Reads the session status from the session query. A failed refetch keeps the cached answer, so a
 * signed-in page stays open. A repeat check with nothing cached stays `unreachable`, because the
 * query itself goes back to pending and would otherwise look like a first load.
 *
 * @param query - The state of {@link sessionQuery}.
 * @returns Whether the person is signed in, signed out, still being checked, or unknown.
 */
export function sessionStatus(
  query: Pick<UseQueryResult<UserMe | null>, "data" | "isFetched" | "isPaused">,
): SessionStatus {
  if (query.data) return "signed-in";
  if (query.data === null) return "signed-out";
  return query.isFetched || query.isPaused ? "unreachable" : "loading";
}

/**
 * Hook to retrieve currently authenticated user profile and active launch contexts.
 *
 * @returns User profile, launch contexts, embed status and session status. `isLoading` and
 *   `isError` follow `status`: a failed refetch with a cached user is not an error.
 */
export function useAuth() {
  const query = useQuery(sessionQuery);
  const status = sessionStatus(query);

  const contexts: UserContext[] = query.data?.contexts ?? [];
  const activeContextId = query.data?.context_id ?? null;
  const activeContextTitle = query.data?.context_title ?? null;

  return {
    status,
    user: query.data ?? null,
    contexts,
    activeContextId,
    activeContextTitle,
    isEmbedded: isEmbeddedInIframe(),
    isLoading: status === "loading",
    isFetching: query.isFetching,
    isError: status === "unreachable",
    error: query.error,
    refetch: query.refetch,
  };
}
