/**
 * React Query hooks for bringing data over from another system: the imports, their rows, the steps
 * that staff start, and the officer seats that wait for approval. Campus staff only.
 */

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { api } from "../lib/api";
import { isImportRunning } from "../lib/imports";
import type {
  ImportBatch,
  ImportChoices,
  ImportedSeat,
  ImportRow,
  ImportRowAction,
  ImportSeatDecision,
  PaginatedResponse,
} from "../types";

const IMPORTS_KEY = ["imports"] as const;
const SEATS_KEY = ["imported-seats"] as const;
/**
 * Key of one import in the query cache.
 *
 * @param id - The import.
 * @returns The key.
 */
export const importKey = (id: string) => [...IMPORTS_KEY, "detail", id] as const;
/** How often a page asks how far a running import is. */
export const IMPORT_POLL_MS = 3000;
/** The same after a request that failed, for example while the server restarts. */
const FAILED_POLL_MS = 15_000;
/** How many seats one decision can hold. The API refuses more. */
export const SEATS_PER_DECISION = 200;
/**
 * Nothing that staff start here waits for a connection. By default a click without one would run
 * later, also after they changed their mind.
 */
const AT_ONCE = { networkMode: "always" } as const;

/**
 * When to ask again for an import, or for a page of them.
 *
 * @param isRunning - Whether a job works on one of them.
 * @param hasFailed - Whether the last request failed.
 * @returns The wait in milliseconds, or false when nothing changes by itself.
 */
function pollInterval(isRunning: boolean, hasFailed: boolean): number | false {
  if (!isRunning) return false;
  return hasFailed ? FAILED_POLL_MS : IMPORT_POLL_MS;
}

/**
 * Loads a page of imports, newest first. While one of them runs, it asks again every few seconds.
 *
 * @param page - 1-based page number.
 * @returns Query with the imports.
 */
export function useImportBatches(page: number) {
  return useQuery<PaginatedResponse<ImportBatch>>({
    queryKey: [...IMPORTS_KEY, "list", page],
    queryFn: () => api.imports.list(page),
    placeholderData: keepPreviousData,
    refetchInterval: ({ state }) =>
      pollInterval(state.data?.results.some(isImportRunning) ?? false, state.status === "error"),
  });
}

/**
 * Loads one import. While a job works on it, it asks again every few seconds, and less often after
 * a request that failed. It also asks when somebody comes back to the window, because a colleague
 * can have gone on with the import.
 *
 * @param id - The import.
 * @returns Query with the import.
 */
export function useImportBatch(id: string) {
  const query = useQuery<ImportBatch>({
    queryKey: importKey(id),
    queryFn: () => api.imports.get(id),
    refetchInterval: ({ state }) =>
      pollInterval(
        state.data !== undefined && isImportRunning(state.data),
        state.status === "error",
      ),
    refetchOnWindowFocus: true,
  });
  const { refetch } = query;
  useEffect(() => {
    // The option above only notices a tab that was hidden, not a window beside another one.
    const ask = () => refetch({ cancelRefetch: false });
    window.addEventListener("focus", ask);
    return () => window.removeEventListener("focus", ask);
  }, [refetch]);
  return query;
}

/**
 * Loads what staff can choose when they upload a file and set its columns.
 *
 * @returns Query with the kinds of file, the systems used before and the sign-ins.
 */
export function useImportChoices() {
  return useQuery<ImportChoices>({
    queryKey: [...IMPORTS_KEY, "choices"],
    queryFn: () => api.imports.choices(),
  });
}

/**
 * Loads a page of the rows of an import. The rows change with every check and when they are
 * applied, so the state of the import is part of the key and older rows never show.
 *
 * @param batch - The import.
 * @param action - Only rows with this result, or null for all.
 * @param page - 1-based page number.
 * @returns Query with the rows.
 */
export function useImportRows(batch: ImportBatch, action: ImportRowAction | null, page: number) {
  return useQuery<PaginatedResponse<ImportRow>>({
    queryKey: [
      ...IMPORTS_KEY,
      "rows",
      batch.id,
      batch.validated_at,
      batch.finished_at,
      action,
      page,
    ],
    queryFn: () => api.imports.rows(batch.id, { action, page }),
    placeholderData: keepPreviousData,
  });
}

/**
 * Uploads a file.
 *
 * @returns Mutation taking the form fields of the upload.
 */
export function useCreateImport() {
  const queryClient = useQueryClient();
  return useMutation<ImportBatch, Error, FormData>({
    ...AT_ONCE,
    mutationFn: (form) => api.imports.create(form),
    // Also after a refusal: a sign-in can have been switched off since the form was opened.
    onSettled: () => queryClient.invalidateQueries({ queryKey: IMPORTS_KEY }),
  });
}

/**
 * A step that staff start on an import. `mapping` saves the columns and checks the rows. `apply`
 * says which check of the rows staff reviewed.
 */
export type ImportStep =
  | { action: "reread" | "cancel" }
  | { action: "apply"; validatedAt: string | null }
  | { action: "mapping"; mapping: Record<string, string> };

/**
 * Starts the next step of an import, or cancels it.
 *
 * @param id - The import.
 * @returns Mutation taking the step. The page shows the new state at once.
 */
export function useImportStep(id: string) {
  const queryClient = useQueryClient();
  return useMutation<ImportBatch, Error, ImportStep>({
    ...AT_ONCE,
    mutationFn: (step) => {
      if (step.action === "mapping") return api.imports.setMapping(id, step.mapping);
      if (step.action === "apply") return api.imports.apply(id, step.validatedAt);
      return api.imports.act(id, step.action);
    },
    onSuccess: (batch) => queryClient.setQueryData(importKey(id), batch),
    // Also after a refusal: a colleague may have gone on with it, and the page then shows that.
    onSettled: () => queryClient.invalidateQueries({ queryKey: IMPORTS_KEY }),
  });
}

/** The officer seats that wait for a decision. */
export interface WaitingSeats {
  /** How many wait in total. */
  count: number;
  /** The first of them, as many as one decision can hold. */
  seats: ImportedSeat[];
}

/**
 * Loads the officer seats of all imports that wait for approval, up to the number that can be
 * decided at once. The next ones follow when these are decided.
 *
 * @returns Query with the seats and how many there are in total.
 */
export function useImportedSeats() {
  return useQuery<WaitingSeats>({
    queryKey: [...SEATS_KEY, "list"],
    queryFn: async () => {
      const seats: ImportedSeat[] = [];
      for (let page = 1; ; page += 1) {
        const { count, next, results } = await api.imports.seats(page);
        seats.push(...results);
        if (!next || seats.length >= SEATS_PER_DECISION) {
          return { count, seats: seats.slice(0, SEATS_PER_DECISION) };
        }
      }
    },
  });
}

/**
 * Counts the officer seats that wait for approval, for the notice on the list of imports.
 *
 * @returns Query with the number of seats.
 */
export function useWaitingSeatCount() {
  return useQuery<PaginatedResponse<ImportedSeat>, Error, number>({
    queryKey: [...SEATS_KEY, "count"],
    queryFn: () => api.imports.seats(1),
    select: ({ count }) => count,
  });
}

/**
 * Approves or declines officer seats.
 *
 * @returns Mutation taking the decision. It answers with the seats as they are now, because one
 *   that could not be given is skipped, and a colleague may have decided one before.
 */
export function useDecideImportedSeats() {
  const queryClient = useQueryClient();
  return useMutation<ImportedSeat[], Error, ImportSeatDecision>({
    ...AT_ONCE,
    mutationFn: (decision) => api.imports.decideSeats(decision),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["organizations"] });
      // Also after a failure, because each seat is saved on its own. The answer waits for the list.
      return queryClient.invalidateQueries({ queryKey: SEATS_KEY });
    },
  });
}
