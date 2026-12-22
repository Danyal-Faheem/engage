/**
 * React Query hooks for student organizations and club catalog data.
 */

import {
  keepPreviousData,
  type QueryClient,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  AuditEvent,
  Organization,
  OrganizationCategory,
  OrganizationWrite,
  PaginatedResponse,
  PublicMember,
} from "../types";
import { useAuth } from "./useAuth";

/**
 * Filter and search options for the organizations infinite query.
 */
export interface UseOrganizationsOptions {
  /** Optional search text, matched against club names and descriptions. */
  q?: string;
  /** Optional backend category filter (e.g. 'engineering_tech', 'academic'). */
  category?: OrganizationCategory;
  /** Optional LTI course context identifier. */
  context?: string;
}

/**
 * Infinite query hook for paginated campus organizations.
 *
 * @param options - Search and category filter parameters.
 * @returns TanStack Infinite Query result with paginated organizations.
 */
export function useOrganizations(options: UseOrganizationsOptions = {}) {
  const { q, category, context } = options;

  return useInfiniteQuery<PaginatedResponse<Organization>>({
    queryKey: ["organizations", { q, category, context }],
    queryFn: ({ pageParam, signal }) =>
      api.organizations.list({
        page: typeof pageParam === "number" ? pageParam : 1,
        q,
        category,
        context,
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
    staleTime: 1000 * 60,
  });
}

/**
 * Hook for fetching a single organization's detailed profile.
 *
 * @param slugOrId - Organization slug or UUID.
 * @param context - Optional course context ID.
 */
export function useOrganization(slugOrId?: string | null, context?: string) {
  return useQuery<Organization>({
    queryKey: ["organizations", "detail", slugOrId, { context }],
    queryFn: () =>
      slugOrId
        ? api.organizations.getDetail(slugOrId, context)
        : Promise.reject(new Error("Organization identifier required")),
    enabled: Boolean(slugOrId),
  });
}

/**
 * Hook for retrieving members of an organization.
 *
 * @param slugOrId - Organization slug or UUID.
 * @param status - Optional membership status filter (e.g. 'active', 'pending', 'removed').
 * @param search - Optional search text. The previous matches stay on screen while new ones load.
 */
export function useOrganizationMembers(slugOrId?: string | null, status?: string, search?: string) {
  return useQuery<PublicMember[]>({
    queryKey: ["organizations", "members", slugOrId, { status, search }],
    queryFn: () =>
      slugOrId ? api.organizations.getMembers(slugOrId, status, search) : Promise.resolve([]),
    enabled: Boolean(slugOrId),
    placeholderData: search ? keepPreviousData : undefined,
  });
}

/**
 * Hook for retrieving paginated organization audit log entries (officers and staff only).
 *
 * @param slugOrId - Organization slug or UUID.
 * @param page - 1-based page number.
 */
export function useOrganizationAuditEvents(slugOrId?: string | null, page = 1) {
  return useQuery<PaginatedResponse<AuditEvent>>({
    queryKey: ["organizations", "audit-events", slugOrId, { page }],
    queryFn: ({ signal }) =>
      slugOrId
        ? api.organizations.getAuditEvents(slugOrId, { page, signal })
        : Promise.resolve({ count: 0, results: [] }),
    enabled: Boolean(slugOrId),
    placeholderData: keepPreviousData,
  });
}

/**
 * Mutation hook for joining an organization.
 */
export function useJoinOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (orgId: string) => api.organizations.join(orgId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      // Officer clubs come from auth/me, so a change to membership refreshes that list too.
      queryClient.invalidateQueries({ queryKey: ["auth", "me"] });
    },
  });
}

/**
 * Refreshes every query a follow change touches: the club directory and profiles, and the events
 * list, whose Following filter reads the same follows.
 *
 * @param queryClient - The client to invalidate queries on.
 */
export function invalidateFollowQueries(queryClient: QueryClient): void {
  queryClient.invalidateQueries({ queryKey: ["organizations"] });
  queryClient.invalidateQueries({ queryKey: ["events"] });
}

/**
 * Mutation hook for following a club without joining it, or stopping a follow. Repeating a
 * request is safe, so a double tap cannot create two follows.
 */
export function useFollowOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, follow }: { id: string; follow: boolean }) =>
      api.organizations.follow(id, follow),
    onSettled: () => invalidateFollowQueries(queryClient),
  });
}

/**
 * Mutation hook for leaving an organization.
 */
export function useLeaveOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (orgId: string) => api.organizations.leave(orgId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      // Officer clubs come from auth/me, so a change to membership refreshes that list too.
      queryClient.invalidateQueries({ queryKey: ["auth", "me"] });
    },
  });
}

/**
 * Mutation hook for updating an organization's profile.
 */
export function useUpdateOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: Partial<Organization> }) =>
      api.organizations.update(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      // Officer clubs come from auth/me, so a change to membership refreshes that list too.
      queryClient.invalidateQueries({ queryKey: ["auth", "me"] });
    },
  });
}

/**
 * Organization fields needed to pick a host club.
 */
export type ManageableOrganization = Pick<Organization, "id" | "name" | "slug">;

/**
 * Walks every page of the organization directory. Staff can see all active clubs, and the
 * directory pages at the server's fixed page size.
 *
 * @returns All organizations visible to the caller.
 */
async function fetchEveryOrganization(): Promise<Organization[]> {
  const all: Organization[] = [];
  let page = 1;
  let hasNext = true;
  while (hasNext) {
    const response = await api.organizations.list({ page });
    all.push(...response.results);
    hasNext = Boolean(response.next);
    page += 1;
  }
  return all;
}

/**
 * Clubs the signed-in user may schedule events for: every active club for campus staff, and
 * otherwise only the clubs where they are an active officer.
 *
 * @param options - `isStaff` picks the source; `enabled` gates both requests.
 * @returns Clubs plus the query state the event form needs to render.
 */
export function useManageableOrganizations(options: { isStaff: boolean; enabled: boolean }) {
  const { isStaff, enabled } = options;
  // Officer clubs come from auth/me, the same list the Manage menu and the route guard read.
  const auth = useAuth();
  const everyClub = useQuery<Organization[]>({
    queryKey: ["organizations", "manageable"],
    queryFn: fetchEveryOrganization,
    enabled: enabled && isStaff,
    staleTime: 1000 * 60,
  });

  if (isStaff) {
    const organizations: ManageableOrganization[] = everyClub.data ?? [];
    return { organizations, isPending: everyClub.isPending, isError: everyClub.isError };
  }
  const organizations: ManageableOrganization[] = auth.user?.manages_organizations ?? [];
  return { organizations, isPending: auth.isLoading, isError: auth.isError };
}

/**
 * Mutation hook for creating a campus organization (campus staff only).
 */
export function useCreateOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: OrganizationWrite) => api.organizations.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
    },
  });
}

/**
 * Mutation hook for archiving an organization (campus administrators).
 */
export function useArchiveOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (orgId: string) => api.organizations.archive(orgId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
    },
  });
}

/**
 * Mutation hook for making an inactive club active again (campus staff only). Refreshes the
 * club lists and the club page, so the status badge and the Reactivate action update.
 */
export function useReactivateOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (orgId: string) => api.organizations.reactivate(orgId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
    },
  });
}

/**
 * Parameters for updating member status.
 */
export interface UpdateMemberStatusParams {
  orgId: string;
  action: "approve" | "decline" | "remove" | "restore";
  userId?: string;
  membershipId?: string;
}

/**
 * Mutation hook for managing membership intake. Officer seats have their own hooks in
 * `useOfficerPositions`.
 */
export function useUpdateMemberStatus() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ orgId, action, userId, membershipId }: UpdateMemberStatusParams) =>
      api.organizations.updateMemberStatus(orgId, action, { userId, membershipId }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
      // Officer clubs come from auth/me, so a change to membership refreshes that list too.
      queryClient.invalidateQueries({ queryKey: ["auth", "me"] });
    },
  });
}
