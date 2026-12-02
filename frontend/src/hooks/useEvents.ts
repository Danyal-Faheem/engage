/**
 * React Query hooks for campus events, RSVPs, attendance PINs, and registrations.
 */

import {
  keepPreviousData,
  type QueryKey,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { api } from "../lib/api";
import { refreshDelayMs } from "../lib/checkinCode";
import { type EventDiscoveryQuery, eventDiscoveryQuery } from "../lib/eventFilters";
import type {
  Attendance,
  AttendeePass,
  CampusEvent,
  CheckInDisplay,
  EventAudience,
  EventCategory,
  EventReviewQueueItem,
  EventReviewRequest,
  EventSeriesScope,
  EventSeriesUpdate,
  EventSeriesWrite,
  EventUpdate,
  EventWrite,
  PaginatedResponse,
  Registration,
  RegistrationStatus,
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
  /** Search text, matched against event titles and descriptions. */
  q?: string;
  /** Only events in the next seven days. */
  thisWeek?: boolean;
  /** Only events of clubs the student follows. */
  following?: boolean;
  /** Only events the student marked interested. */
  interested?: boolean;
  /** Only events that provide food. */
  freeFood?: boolean;
}

/**
 * The React Query key of an events list. The discovery query carries only the filters that are on,
 * and "This week" carries its date bounds, so a page that never sets a filter (the Next up strip)
 * shares the cached list of a page that sets it off, and a midnight rollover starts a new list.
 *
 * @param options - The events query options; only the tab and the list filters are read.
 * @param discovery - The discovery query, from `eventDiscoveryQuery`.
 * @returns The query key.
 */
export function eventsListKey(options: UseEventsOptions, discovery: EventDiscoveryQuery): QueryKey {
  const { tab = "upcoming", category, audience, context, organization } = options;
  return ["events", { tab, category, audience, context, organization, ...discovery }];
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
  // Built during render, not in the query function, so the key and every page share the same bounds.
  const discovery = eventDiscoveryQuery({
    q: normalizedOptions.q,
    thisWeek: normalizedOptions.thisWeek,
    following: normalizedOptions.following,
    interested: normalizedOptions.interested,
    freeFood: normalizedOptions.freeFood,
  });

  return useInfiniteQuery<PaginatedResponse<CampusEvent>>({
    queryKey: eventsListKey(normalizedOptions, discovery),
    queryFn: ({ pageParam, signal }) =>
      api.events.list({
        page: typeof pageParam === "number" ? pageParam : 1,
        tab,
        category,
        audience,
        context,
        organization,
        discovery,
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
 * The first page of a club's published events that have not ended, latest start first. The club
 * checklist reads it to see whether any published event is still to come. The key starts with
 * "events", so event changes refresh it.
 *
 * @param organizationId - The club's id.
 * @returns The first page of events, or an error or pending state.
 */
export function useClubPublishedEvents(organizationId: string) {
  return useQuery<PaginatedResponse<CampusEvent>>({
    queryKey: ["events", "club-published", organizationId],
    queryFn: ({ signal }) =>
      api.events.list({
        tab: "upcoming",
        organization: organizationId,
        status: "published",
        ordering: "-starts_at",
        signal,
      }),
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
 * Hook for retrieving registrations for an event (officers/admins only). Without a status it
 * returns every registration; with one it returns only that status, in queue order for waitlisted.
 *
 * @param eventId - Event UUID.
 * @param status - Optional registration status to filter by.
 */
export function useEventRegistrations(eventId?: string | null, status?: RegistrationStatus) {
  return useQuery<Registration[]>({
    queryKey: ["events", "registrations", eventId, status ?? null],
    queryFn: () => (eventId ? api.events.getRegistrations(eventId, status) : Promise.resolve([])),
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
 * Refreshes everything a seat change touches: the inbox bell (RSVP, cancel and claim write inbox
 * rows), the event lists and detail, the involvement portfolio and the audit log.
 *
 * @param queryClient - The client to invalidate queries on.
 */
function invalidateSeatQueries(queryClient: ReturnType<typeof useQueryClient>): void {
  queryClient.invalidateQueries({ queryKey: ["notifications"] });
  queryClient.invalidateQueries({ queryKey: ["events"] });
  queryClient.invalidateQueries({ queryKey: ["involvement"] });
  queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
}

/**
 * Mutation hook for event RSVP registration. On a full event with a waitlist, the result is a
 * waitlisted registration rather than a seat. Pass `answers` when the event asks questions.
 */
export function useRsvpEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, answers }: { eventId: string; answers?: Record<string, unknown> }) =>
      api.events.rsvp(eventId, answers),
    onSuccess: () => invalidateSeatQueries(queryClient),
  });
}

/**
 * Mutation hook for marking an event "Interested" or clearing the mark. It is a personal bookmark:
 * it does not register the student and sends no notice.
 */
export function useSetEventInterest() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, interested }: { eventId: string; interested: boolean }) =>
      api.events.setInterest(eventId, interested),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
    },
  });
}

/**
 * Mutation hook for claiming a spot offered from the waitlist. Fails when the offer has lapsed.
 */
export function useClaimOffer() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.claimOffer(eventId),
    // Also after a failure, so an offer that lapsed or was given away shows its current state.
    onSettled: () => invalidateSeatQueries(queryClient),
  });
}

/**
 * Compatibility alias for useRsvpEvent.
 */
export const useRsvpMutation = useRsvpEvent;

/**
 * Mutation hook that ends the caller's registration: cancels an RSVP, leaves the waitlist, or gives
 * up an offered spot.
 */
export function useCancelRsvpEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.cancelRsvp(eventId),
    onSuccess: () => invalidateSeatQueries(queryClient),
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
 * Mutation hook for an officer removing someone from the registrations or the waitlist.
 */
export function useRemoveRegistration() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, registrationId }: { eventId: string; registrationId: string }) =>
      api.events.removeRegistration(eventId, registrationId),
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
 * Mutation hook for changing an event's details or cover image. Refreshes every event list and
 * event page, so the new image shows wherever the event appears.
 */
export function useUpdateEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: EventUpdate }) => api.events.update(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
    },
  });
}

/**
 * Mutation hook for changing one date of a repeating event, or the shared details of every upcoming
 * date. Refreshes every event list and event page.
 */
export function useUpdateEventSeries() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      scope,
      occurrenceId,
      data,
    }: {
      id: string;
      scope: "this" | "all";
      occurrenceId: string | null;
      data: EventSeriesUpdate;
    }) => api.eventSeries.update(id, scope, occurrenceId, data),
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
 * Mutation hook for withdrawing an event from review, back to draft.
 */
export function useWithdrawEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.events.withdraw(eventId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Query for the staff review queue: events waiting for a decision. Campus staff only.
 *
 * @param enabled - Set false to skip the request for people who are not staff.
 */
export function useEventReviewQueue(enabled = true) {
  return useQuery<EventReviewQueueItem[]>({
    queryKey: ["events", "review-queue"],
    queryFn: () => api.events.reviewQueue(),
    enabled,
  });
}

/**
 * Mutation hook for a staff decision on an event: approve it, or request changes with a comment.
 */
export function useReviewEvent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, body }: { eventId: string; body: EventReviewRequest }) =>
      api.events.review(eventId, body),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for adding a co-hosting club to an event.
 */
export function useAddCoHost() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, organizationId }: { eventId: string; organizationId: string }) =>
      api.events.addCoHost(eventId, organizationId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for removing a co-hosting club from an event.
 */
export function useRemoveCoHost() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ eventId, organizationId }: { eventId: string; organizationId: string }) =>
      api.events.removeCoHost(eventId, organizationId),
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
 * Mutation hook for creating a repeating event. Its dates start as drafts.
 */
export function useCreateEventSeries() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: EventSeriesWrite) => api.eventSeries.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
    },
  });
}

/**
 * Mutation hook for publishing every upcoming draft date of a repeating event.
 */
export function usePublishEventSeries() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (seriesId: string) => api.eventSeries.publish(seriesId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["organizations", "audit-events"] });
    },
  });
}

/**
 * Mutation hook for cancelling one date, the dates from it onwards, or a whole repeating event.
 */
export function useCancelEventSeries() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      seriesId,
      scope,
      occurrenceId,
    }: {
      seriesId: string;
      scope: EventSeriesScope;
      occurrenceId?: string;
    }) => api.eventSeries.cancel(seriesId, scope, occurrenceId),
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
