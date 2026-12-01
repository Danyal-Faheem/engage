/**
 * React Query hooks for club and course space updates (announcements). Every write refreshes all
 * announcement feeds, so the list, the compose sheet and the Overview section stay in step.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { Announcement, AnnouncementEdit, AnnouncementWrite } from "../types";

/** Query key prefix shared by every announcement feed. */
const FEEDS_KEY = ["organizations", "announcements"] as const;

/**
 * Loads the updates the signed-in viewer may read for one club or course space.
 *
 * @param orgIdOrSlug - Organization id or slug, or null to skip the request.
 * @returns React Query result with the feed, newest first.
 */
export function useAnnouncements(orgIdOrSlug: string | null | undefined) {
  return useQuery<Announcement[]>({
    queryKey: [...FEEDS_KEY, orgIdOrSlug],
    queryFn: () => api.organizations.getAnnouncements(orgIdOrSlug as string),
    enabled: Boolean(orgIdOrSlug),
  });
}

/**
 * Posts an update to a club or course space.
 *
 * @param orgId - Organization id.
 * @returns Mutation that posts an update and refreshes the feeds.
 */
export function useCreateAnnouncement(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<Announcement, Error, AnnouncementWrite>({
    mutationFn: (data) => api.organizations.createAnnouncement(orgId, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: FEEDS_KEY }),
  });
}

/**
 * Changes the title or body of an update. Only its author may, within the edit window.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the announcement id and the changed fields.
 */
export function useUpdateAnnouncement(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<Announcement, Error, { id: string } & AnnouncementEdit>({
    mutationFn: ({ id, ...data }) => api.organizations.updateAnnouncement(orgId, id, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: FEEDS_KEY }),
  });
}

/**
 * Removes an update for everyone and deletes the inbox items it produced.
 *
 * @param orgId - Organization id.
 * @returns Mutation taking the announcement id.
 */
export function useRemoveAnnouncement(orgId: string) {
  const queryClient = useQueryClient();
  return useMutation<Announcement, Error, string>({
    mutationFn: (id) => api.organizations.removeAnnouncement(orgId, id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: FEEDS_KEY }),
  });
}
