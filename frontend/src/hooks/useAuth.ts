/**
 * Authentication and current session identity hook.
 */

import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { isEmbeddedInIframe } from "../lib/auth";
import type { UserContext, UserMe } from "../types";

/**
 * Hook to retrieve currently authenticated user profile and active launch contexts.
 *
 * @returns User profile, launch contexts, embed status, and loading/error states.
 */
export function useAuth() {
  const query = useQuery<UserMe>({
    queryKey: ["auth", "me"],
    queryFn: () => api.auth.getMe(),
    staleTime: 1000 * 60 * 5,
    retry: false,
  });

  const contexts: UserContext[] = query.data?.contexts ?? [];
  const activeContextId = query.data?.context_id ?? null;
  const activeContextTitle = query.data?.context_title ?? null;

  return {
    user: query.data,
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
