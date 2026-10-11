import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { CampusEvent, PublicMember } from "../types";

/**
 * Hook for querying events filtered by tab (upcoming, past, my rsvps).
 */
export function useEvents(filterTab: "upcoming" | "past" | "rsvps") {
  return useQuery<CampusEvent[]>({
    queryKey: ["events", { filterTab }],
    queryFn: () => api.events.list(filterTab),
    staleTime: 1000 * 30,
  });
}

/**
 * Mutation hook for event RSVP registration.
 */
export function useRsvpMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.rsvp(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
    },
  });
}

/**
 * Mutation hook for canceling event RSVP registration.
 */
export function useCancelRsvpMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.cancelRsvp(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
    },
  });
}

/**
 * Mutation hook for self-check-in with PIN code.
 */
export function useSelfCheckInMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, pin }: { eventId: string; pin: string }) =>
      api.events.selfCheckIn(eventId, pin),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
    },
  });
}

/**
 * Hook for retrieving registered attendees for an event (officers/admins only).
 */
export function useEventRegistrations(eventId: string | null) {
  return useQuery<PublicMember[]>({
    queryKey: ["events", "registrations", eventId],
    queryFn: () => (eventId ? api.events.getRegistrations(eventId) : Promise.resolve([])),
    enabled: Boolean(eventId),
  });
}
