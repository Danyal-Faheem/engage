/**
 * React Query hooks for the involvement record and its share links. Creating or turning off a link
 * refreshes the list of live links. A create response, which carries the token, is never cached:
 * the page holds it in local state for the one display, so it is gone once the page is left.
 */

import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  InvolvementRecord,
  PublicInvolvementRecord,
  RecordShare,
  RecordShareCreated,
  RecordShareExpiry,
} from "../types";

/** React Query key for the signed-in student's own record. */
export const RECORD_QUERY_KEY = ["involvement-record"] as const;

/** React Query key for the student's live share links. */
export const RECORD_SHARES_QUERY_KEY = ["involvement-record-shares"] as const;

/**
 * Query options for the student's own record.
 *
 * @returns Options that read the record through the API.
 */
export function involvementRecordQueryOptions() {
  return queryOptions<InvolvementRecord>({
    queryKey: RECORD_QUERY_KEY,
    queryFn: () => api.record.get(),
    staleTime: 1000 * 60,
  });
}

/**
 * Query options for the student's live share links.
 *
 * @returns Options that list the live links, without their tokens.
 */
export function recordSharesQueryOptions() {
  return queryOptions<RecordShare[]>({
    queryKey: RECORD_SHARES_QUERY_KEY,
    queryFn: () => api.record.listShares(),
  });
}

/**
 * Query options for a shared record, read by its token.
 *
 * A dead link is answered with 404 and that answer is final, so the query is not retried.
 *
 * @param token - The raw token from the link.
 * @returns Options that read the shared record without a session.
 */
export function publicRecordQueryOptions(token: string) {
  return queryOptions<PublicInvolvementRecord>({
    queryKey: ["public-involvement-record", token] as const,
    queryFn: () => api.record.getPublic(token),
    retry: false,
  });
}

/**
 * Reads the student's own involvement record.
 *
 * @returns Query for the record.
 */
export function useInvolvementRecord() {
  return useQuery(involvementRecordQueryOptions());
}

/**
 * Reads the student's live share links.
 *
 * @returns Query for the live links.
 */
export function useRecordShares() {
  return useQuery(recordSharesQueryOptions());
}

/**
 * Creates a share link. The list of live links is refreshed on success.
 *
 * @returns Mutation that resolves to the new link, including its one-time path.
 */
export function useCreateRecordShare() {
  const queryClient = useQueryClient();
  return useMutation<RecordShareCreated, Error, RecordShareExpiry>({
    mutationFn: (expiresInDays) => api.record.createShare(expiresInDays),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: RECORD_SHARES_QUERY_KEY }),
  });
}

/**
 * Turns off a share link. The list of live links is refreshed on success.
 *
 * @returns Mutation that takes the link's id.
 */
export function useRevokeRecordShare() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: (shareId) => api.record.revokeShare(shareId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: RECORD_SHARES_QUERY_KEY }),
  });
}

/**
 * Reads a shared record by its token.
 *
 * @param token - The raw token from the link.
 * @returns Query for the shared record, which fails with 404 for a link that is not live.
 */
export function usePublicInvolvementRecord(token: string) {
  return useQuery(publicRecordQueryOptions(token));
}
