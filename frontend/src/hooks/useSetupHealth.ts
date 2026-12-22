/**
 * React Query hooks for the setup page: the checks and the checklist, a connection check in the
 * background worker, the manual checklist items and the test email. Campus staff only.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { connectionState } from "../lib/setupHealth";
import type { SetupAcknowledge, SetupHealth, SetupNetworkRun } from "../types";

/** How long the banner reuses an answer, in one open tab. */
const BANNER_FRESH_MS = 60 * 60 * 1000;
/** Query key that the page and the banner share. */
const SETUP_KEY = ["setup-health"] as const;
/** How often the page looks for the result of a connection check. */
export const CHECK_POLL_MS = 5000;

/**
 * Loads the setup page. While a connection check runs, it asks again every few seconds. It stops
 * once the check is finished or looks stuck, or when a request fails.
 *
 * @returns Query with the checks, the checklist and the last connection check.
 */
export function useSetupHealth() {
  return useQuery<SetupHealth>({
    queryKey: SETUP_KEY,
    queryFn: () => api.setup.health(),
    refetchInterval: ({ state }) =>
      state.data && state.status !== "error" && connectionState(state.data) === "checking"
        ? CHECK_POLL_MS
        : false,
  });
}

/**
 * Counts the failures for the banner on the home page. Staff open that page often, so one open tab
 * reuses the answer for an hour. A reload of the browser asks again.
 *
 * @returns Query with the number of checks that fail.
 */
export function useSetupFailureCount() {
  return useQuery<SetupHealth, Error, number>({
    queryKey: SETUP_KEY,
    queryFn: () => api.setup.health(),
    staleTime: BANNER_FRESH_MS,
    gcTime: BANNER_FRESH_MS,
    select: (health) => health.checks.filter((check) => check.level === "fail").length,
  });
}

/**
 * Asks the background worker to test the connections to the LMS.
 *
 * @returns Mutation that starts the check and reloads the page's data.
 */
export function useRunNetworkChecks() {
  const queryClient = useQueryClient();
  return useMutation<SetupNetworkRun, Error, void>({
    mutationFn: () => api.setup.runNetworkChecks(),
    // Also after a refusal: a colleague may have started one, and the page then shows it.
    onSettled: () => queryClient.invalidateQueries({ queryKey: SETUP_KEY }),
  });
}

/** What to change on a manual checklist item. */
export interface AcknowledgeChange {
  /** The item's key. */
  key: string;
  /** The note to store with it, or null to take the mark back. */
  note: string | null;
}

/**
 * Marks a manual checklist item as done, or takes the mark back.
 *
 * @returns Mutation taking the item's key and the note.
 */
export function useAcknowledgeSetupItem() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, AcknowledgeChange>({
    mutationFn: ({ key, note }) =>
      note === null
        ? api.setup.unacknowledge(key)
        : api.setup.acknowledge({ key: key as SetupAcknowledge["key"], note }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SETUP_KEY }),
  });
}

/**
 * Sends a test email to the signed-in staff member.
 *
 * @returns Mutation that queues the email.
 */
export function useSendTestEmail() {
  return useMutation<void, Error, void>({ mutationFn: () => api.setup.sendTestEmail() });
}
