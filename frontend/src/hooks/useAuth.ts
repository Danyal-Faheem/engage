/**
 * Authentication and current session identity hook.
 */

import { useQuery } from "@tanstack/react-query";
import { ApiError, api } from "../lib/api";
import { isEmbeddedInIframe } from "../lib/auth";
import type { UserContext, UserMe } from "../types";

/**
 * Hook to retrieve currently authenticated user profile and active launch contexts.
 *
 * @returns User profile, launch contexts, embed status, and loading/error states.
 */
export function useAuth() {
  const query = useQuery<UserMe | null>({
    queryKey: ["auth", "me"],
    queryFn: async () => {
      try {
        return await api.auth.getMe();
      } catch (err) {
        if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
          return null;
        }
        throw err;
      }
    },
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
