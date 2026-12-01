/**
 * React Query hooks for content reports: filing a report as a member, and the staff queue that
 * resolves them. A resolution refreshes the queue and the feeds it can change.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  ContentReport,
  ContentReportCreate,
  ContentReportQueueItem,
  ContentReportResolve,
  ContentReportResolved,
} from "../types";

/** Query key of the staff queue. */
const QUEUE_KEY = ["content-reports", "queue"] as const;

/**
 * Loads the reported items that have open reports. Campus staff only, so pass `enabled` false for
 * everyone else.
 *
 * @param enabled - Whether to fetch the queue at all.
 * @returns React Query result with the queue, newest report first.
 */
export function useContentReportQueue(enabled: boolean) {
  return useQuery<ContentReportQueueItem[]>({
    queryKey: QUEUE_KEY,
    queryFn: () => api.contentReports.queue(),
    enabled,
  });
}

/**
 * Files a report on an update, event or club the member can see.
 *
 * @returns Mutation that files the report.
 */
export function useFileContentReport() {
  return useMutation<ContentReport, Error, ContentReportCreate>({
    mutationFn: (data) => api.contentReports.file(data),
  });
}

/**
 * Resolves the open reports on one item, and refreshes the queue and the feeds it can change. A
 * refused resolution also refreshes the queue, so the staff member sees the newest reports.
 *
 * @returns Mutation taking the id of any open report on the item, and the action.
 */
export function useResolveContentReport() {
  const queryClient = useQueryClient();
  return useMutation<ContentReportResolved, Error, { reportId: string } & ContentReportResolve>({
    mutationFn: ({ reportId, ...data }) => api.contentReports.resolve(reportId, data),
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: QUEUE_KEY }),
        queryClient.invalidateQueries({ queryKey: ["organizations", "announcements"] }),
        queryClient.invalidateQueries({ queryKey: ["events"] }),
      ]),
    // A refused resolution usually means the queue is stale, so reload it.
    onError: () => queryClient.invalidateQueries({ queryKey: QUEUE_KEY }),
  });
}
