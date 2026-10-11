import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { api } from "../lib/api";
import {
  DEFAULT_DEV_PERSONA,
  DEV_PERSONAS,
  getSavedPersonaId,
  isEmbeddedInIframe,
  savePersonaId,
} from "../lib/auth";
import type { DevPersona, UserMe } from "../types";

/**
 * Authentication and Persona state hook.
 *
 * Provides current user context, LTI embed detection, and dev persona switching
 * with automatic React Query cache invalidation across all views.
 */
export function useAuth() {
  const queryClient = useQueryClient();
  const [activePersonaId, setActivePersonaId] = useState<string>(getSavedPersonaId);
  const embedded = isEmbeddedInIframe();

  const userQuery = useQuery<UserMe>({
    queryKey: ["auth", "me", activePersonaId],
    queryFn: () => api.auth.getMe(),
    staleTime: 1000 * 60 * 5,
  });

  const activePersona: DevPersona =
    DEV_PERSONAS.find((p) => p.id === activePersonaId) ?? DEFAULT_DEV_PERSONA;

  const switchPersona = useCallback(
    (personaId: string) => {
      savePersonaId(personaId);
      setActivePersonaId(personaId);
      queryClient.invalidateQueries();
    },
    [queryClient],
  );

  return {
    user: userQuery.data,
    persona: activePersona,
    personas: DEV_PERSONAS,
    isEmbedded: embedded,
    isLoading: userQuery.isLoading,
    switchPersona,
  };
}
