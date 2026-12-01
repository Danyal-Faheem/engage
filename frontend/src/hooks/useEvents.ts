/**
 * React Query hooks for campus events, RSVPs, attendance PINs, and registrations.
 */

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  Attendance,
  CampusEvent,
  EventAudience,
  EventCategory,
  EventWrite,
  PaginatedResponse,
  Registration,
} from "../types";

/**
 * Filter parameters for querying events.
 */
export interface UseEventsOptions {
  /** Tab filter: upcoming, mine (user's RSVPs), or past. */
  tab?: "upcoming" | "mine" | "past";
  /** Backend event category filter (e.g. 'workshop'). */
  category?: EventCategory;
  /** Backend audience filter ('campus' or 'member'). */
  audience?: EventAudience;
  /** Optional LTI course context identifier. */
  context?: string;
  /** Optional hosting organization UUID, used by course space profiles. */
  organization?: string;
}

/**
 * Infinite query hook for paginated campus events.
 *
 * @param options - Event query options.
 */
export function useEvents(options: UseEventsOptions | "upcoming" | "mine" | "past" = {}) {
  const normalizedOptions: UseEventsOptions =
    typeof options === "string" ? { tab: options } : options;
  const { tab = "upcoming", category, audience, context, organization } = normalizedOptions;

  return useInfiniteQuery<PaginatedResponse<CampusEvent>>({
    queryKey: ["events", { tab, category, audience, context, organization }],
    queryFn: ({ pageParam, signal }) =>
      api.events.list({
        page: typeof pageParam === "number" ? pageParam : 1,
        tab,
        category,
        audience,
        context,
        organization,
        signal,
      }),
    initialPageParam: 1,
    getNextPageParam: (lastPage) => {
      if (!lastPage.next) return undefined;
      try {
        const url = new URL(lastPage.next, window.location.origin);
        const page = url.searchParams.get("page");
        return page ? Number(page) : undefined;
      } catch {
        const match = lastPage.next.match(/[?&]page=(\d+)/);
        return match?.[1] ? Number(match[1]) : undefined;
      }
    },
    placeholderData: keepPreviousData,
    staleTime: 1000 * 30,
  });
}

/**
 * Hook to retrieve a single event by ID.
 *
 * @param id - Event UUID.
 * @param context - Optional course context ID.
 */
export function useEvent(id?: string | null, context?: string) {
  return useQuery<CampusEvent>({
    queryKey: ["events", "detail", id, { context }],
    queryFn: () =>
      id ? api.events.getDetail(id, context) : Promise.reject(new Error("Event ID required")),
    enabled: Boolean(id),
  });
}

/**
 * Hook for retrieving registered attendees for an event (officers/admins only).
 *
 * @param eventId - Event UUID.
 */
export function useEventRegistrations(eventId?: string | null) {
  return useQuery<Registration[]>({
    queryKey: ["events", "registrations", eventId],
    queryFn: () => (eventId ? api.events.getRegistrations(eventId) : Promise.resolve([])),
    enabled: Boolean(eventId),
  });
}

/**
 * Hook for retrieving verified attendance records for an event (officers/admins only).
 *
 * @param eventId - Event UUID.
 */
export function useEventAttendances(eventId?: string | null) {
  return useQuery<Attendance[]>({
    queryKey: ["events", "attendances", eventId],
    queryFn: () => (eventId ? api.events.getAttendances(eventId) : Promise.resolve([])),
    enabled: Boolean(eventId),
  });
}

/**
 * Mutation hook for event RSVP registration.
 */
export function useRsvpEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.rsvp(eventId),
    onSuccess: () => {
      // RSVP and cancel write inbox rows, so the header bell count is refreshed now.
      queryClient.invalidateQueries({ queryKey: ["notifications"] });
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Compatibility alias for useRsvpEvent.
 */
export const useRsvpMutation = useRsvpEvent;

/**
 * Mutation hook for canceling event RSVP registration.
 */
export function useCancelRsvpEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.cancelRsvp(eventId),
    onSuccess: () => {
      // RSVP and cancel write inbox rows, so the header bell count is refreshed now.
      queryClient.invalidateQueries({ queryKey: ["notifications"] });
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Compatibility alias for useCancelRsvpEvent.
 */
export const useCancelRsvpMutation = useCancelRsvpEvent;

/**
 * Mutation hook for self-check-in with a numeric PIN code (CHECKIN_PIN_LENGTH digits).
 */
export function useCheckInEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, pin }: { eventId: string; pin: string }) =>
      api.events.selfCheckIn(eventId, pin),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Compatibility alias for useCheckInEvent.
 */
export const useSelfCheckInMutation = useCheckInEvent;

/**
 * Mutation hook for manager check-in / attendee override.
 */
export function useManagerCheckIn() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      eventId,
      pin,
      registrationId,
      userId,
    }: {
      eventId: string;
      pin?: string;
      registrationId?: string;
      userId?: string;
    }) =>
      api.events.managerCheckIn(eventId, {
        pin,
        registration_id: registrationId,
        user_id: userId,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for rotating the event self-check-in PIN.
 */
export function useRotatePin() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.rotatePin(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for creating an event. The event starts as a draft; campus staff and the hosting
 * club's officers publish it from its detail page.
 */
export function useCreateEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: EventWrite) => api.events.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
    },
  });
}

/**
 * Mutation hook for publishing a draft event.
 */
export function usePublishEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.publish(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for cancelling an event.
 */
export function useCancelEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.cancel(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for voiding or restoring attendee attendance.
 */
export function useUpdateAttendance() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      eventId,
      action,
      registrationId,
      userId,
      attendanceId,
    }: {
      eventId: string;
      action: "void" | "restore";
      registrationId?: string;
      userId?: string;
      attendanceId?: string;
    }) =>
      action === "void"
        ? api.events.voidAttendance(eventId, {
            registration_id: registrationId,
            user_id: userId,
            attendance_id: attendanceId,
          })
        : api.events.restoreAttendance(eventId, {
            registration_id: registrationId,
            user_id: userId,
            attendance_id: attendanceId,
          }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}
