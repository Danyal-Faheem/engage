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
import { refreshDelayMs } from "../lib/checkinCode";
import type {
  Attendance,
  AttendeePass,
  CampusEvent,
  CheckInDisplay,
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
 * Mutation hook for self-check-in with the event PIN (CHECKIN_PIN_LENGTH digits) or a room code
 * from the officer's screen. Pass `code` to use the room code; otherwise `pin` is sent.
 */
export function useCheckInEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, pin, code }: { eventId: string; pin?: string; code?: string }) =>
      api.events.selfCheckIn(eventId, code !== undefined ? { code } : { pin: pin ?? "" }),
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
 * Mutation hook for manager check-in: a scanned attendee pass, a PIN or an attendee override.
 */
export function useManagerCheckIn() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      eventId,
      pin,
      passToken,
      registrationId,
      userId,
    }: {
      eventId: string;
      pin?: string;
      passToken?: string;
      registrationId?: string;
      userId?: string;
    }) =>
      api.events.managerCheckIn(eventId, {
        pin,
        pass_token: passToken,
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
 * The room code and PIN an officer presents, refreshed just after each 30-second window ends.
 * Refetching stops while the server refuses the request, so a forbidden screen does not poll.
 *
 * @param eventId - Event UUID.
 */
export function useCheckInDisplay(eventId?: string | null) {
  return useQuery<CheckInDisplay>({
    queryKey: ["events", "checkin-display", eventId],
    queryFn: () =>
      eventId ? api.events.checkinDisplay(eventId) : Promise.reject(new Error("Event ID required")),
    enabled: Boolean(eventId),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    // The officer's screen may sit in a background window, so keep rotating the code there too.
    refetchIntervalInBackground: true,
    refetchInterval: (query) =>
      query.state.data ? refreshDelayMs(query.state.data.seconds_remaining) : false,
  });
}

/**
 * The signed pass for the signed-in attendee's registration.
 *
 * @param eventId - Event UUID.
 * @param enabled - Set false until the pass is shown, so nothing is fetched early.
 */
export function useAttendeePass(eventId?: string | null, enabled = true) {
  return useQuery<AttendeePass>({
    queryKey: ["events", "pass", eventId],
    queryFn: () =>
      eventId ? api.events.myPass(eventId) : Promise.reject(new Error("Event ID required")),
    enabled: Boolean(eventId) && enabled,
    retry: false,
    staleTime: 60_000,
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
