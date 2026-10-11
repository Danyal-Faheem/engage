import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { Organization, PublicMember } from "../types";

/**
 * Hook for searching and filtering campus organizations.
 *
 * @param search - Optional textual search query for club names or taglines.
 * @param category - Optional category slug (e.g. 'tech', 'academic', 'all').
 */
export function useOrganizations(search?: string, category?: string) {
  return useQuery<Organization[]>({
    queryKey: ["organizations", { search, category }],
    queryFn: () => api.organizations.list(search, category),
    staleTime: 1000 * 60,
  });
}

/**
 * Hook for fetching a single organization's full profile.
 *
 * @param idOrSlug - Organization UUID or slug.
 */
export function useOrganizationDetail(idOrSlug: string | null) {
  return useQuery<Organization>({
    queryKey: ["organizations", "detail", idOrSlug],
    queryFn: () =>
      idOrSlug
        ? api.organizations.getDetail(idOrSlug)
        : Promise.reject(new Error("Organization ID required")),
    enabled: Boolean(idOrSlug),
  });
}

/**
 * Hook for retrieving the public member roster of an organization.
 *
 * @param idOrSlug - Organization UUID or slug.
 */
export function useOrganizationMembers(idOrSlug: string | null) {
  return useQuery<PublicMember[]>({
    queryKey: ["organizations", "members", idOrSlug],
    queryFn: () => (idOrSlug ? api.organizations.getMembers(idOrSlug) : Promise.resolve([])),
    enabled: Boolean(idOrSlug),
  });
}

/**
 * Mutation hook for joining an organization with optimistic count updates.
 */
export function useJoinOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (orgId: string) => api.organizations.join(orgId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
      queryClient.invalidateQueries({ queryKey: ["involvement"] });
    },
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
    },
  });
}

/**
 * Mutation hook for updating organization profile by club officers.
 */
export function useUpdateOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: Partial<Organization> }) =>
      api.organizations.update(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
    },
  });
}
