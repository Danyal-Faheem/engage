/**
 * React Query hooks for a club's officer positions. Every write refreshes the position list, and
 * the club's officer list too, because a rename changes the title shown beside each officer.
 */

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  Membership,
  OfficerAppointment,
  OfficerPosition,
  OfficerPositionEdit,
  OfficerPositionWrite,
} from "../types";

/** Query key prefix shared by every position list. */
const POSITIONS_KEY = ["organizations", "positions"] as const;

/**
 * Query options for a club's officer positions. Exported so the rules can be tested without
 * rendering a component.
 *
 * @param orgIdOrSlug - Organization id or slug, or null to skip the request.
 * @param enabled - Whether the viewer may read the positions.
 * @returns Query key, fetcher and the enabled flag.
 */
export function officerPositionsQueryOptions(
  orgIdOrSlug: string | null | undefined,
  enabled = true,
) {
  return {
    queryKey: [...POSITIONS_KEY, orgIdOrSlug] as const,
    queryFn: () => api.organizations.getOfficerPositions(orgIdOrSlug as string),
    enabled: Boolean(orgIdOrSlug) && enabled,
  };
}

/**
 * Loads a club's officer positions. Only officers and campus staff may read them, so the caller
 * passes `enabled` as false for everyone else.
 *
 * @param orgIdOrSlug - Organization id or slug, or null to skip the request.
 * @param enabled - Whether the viewer may read the positions.
 * @returns React Query result with the positions in display order.
 */
export function useOfficerPositions(orgIdOrSlug: string | null | undefined, enabled = true) {
  return useQuery<OfficerPosition[]>(officerPositionsQueryOptions(orgIdOrSlug, enabled));
}

/**
 * Adds a position to a club. Campus staff only.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the new position's fields.
 */
export function useCreateOfficerPosition(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<OfficerPosition, Error, OfficerPositionWrite>({
    mutationFn: (data) => api.organizations.createOfficerPosition(orgId, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: POSITIONS_KEY }),
  });
}

/**
 * Changes a position's title, primary-contact flag or handover notes.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the position id and the fields to change.
 */
export function useUpdateOfficerPosition(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<OfficerPosition, Error, { id: string } & OfficerPositionEdit>({
    mutationFn: ({ id, ...data }) => api.organizations.updateOfficerPosition(orgId, id, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["organizations"] }),
  });
}

/**
 * Deletes a position that no officer holds. Campus staff only.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the position id.
 */
export function useDeleteOfficerPosition(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: (id) => api.organizations.deleteOfficerPosition(orgId, id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: POSITIONS_KEY }),
  });
}

/**
 * Refreshes everything an officer change touches: the club, its members and positions, the
 * involvement page, and the signed-in user's own list of clubs they manage.
 *
 * @param queryClient - The client to invalidate queries on.
 */
export function invalidateOfficerQueries(queryClient: QueryClient): void {
  queryClient.invalidateQueries({ queryKey: ["organizations"] });
  queryClient.invalidateQueries({ queryKey: ["involvement"] });
  queryClient.invalidateQueries({ queryKey: ["auth", "me"] });
}

/**
 * Appoints a member to an officer seat.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the membership id and the seat's details.
 */
export function useAppointOfficer(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<Membership, Error, { membershipId: string } & OfficerAppointment>({
    mutationFn: ({ membershipId, ...appointment }) =>
      api.organizations.appointOfficer(orgId, membershipId, appointment),
    onSuccess: () => invalidateOfficerQueries(queryClient),
  });
}

/**
 * Ends an officer's seat. They stay a member of the club.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the officer's membership id.
 */
export function useEndOfficerSeat(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<Membership, Error, string>({
    mutationFn: (membershipId) => api.organizations.endOfficerSeat(orgId, membershipId),
    onSuccess: () => invalidateOfficerQueries(queryClient),
  });
}
