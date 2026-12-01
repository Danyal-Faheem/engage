/**
 * Authentication and current session identity hook.
 */

import { useQuery } from "@tanstack/react-query";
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
 * Hook to retrieve currently authenticated user profile and active launch contexts.
 *
 * @returns User profile, launch contexts, embed status, and loading/error states.
 */
export function useAuth() {
  const query = useQuery<UserMe | null>({
    queryKey: ["auth", "me"],
    queryFn: fetchSession,
    staleTime: 1000 * 60 * 5,
    retry: false,
  });

  const contexts: UserContext[] = query.data?.contexts ?? [];
  const activeContextId = query.data?.context_id ?? null;
  const activeContextTitle = query.data?.context_title ?? null;

  return {
    user: query.data ?? null,
    contexts,
    activeContextId,
    activeContextTitle,
    isEmbedded: isEmbeddedInIframe(),
    isLoading: query.isLoading,
    isError: query.isError,
    error: query.error,
    refetch: query.refetch,
  };
}
