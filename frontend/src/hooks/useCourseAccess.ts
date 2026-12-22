/**
 * Whether the student has been added to the course they launched from, checked again while the
 * course list from the LMS is on its way.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCourseContext } from "../context/CourseContext";
import type { CourseAccess, UserContext } from "../types";
import { fetchSession, sessionQuery, useAuth } from "./useAuth";

const FIRST_CHECK_MS = 4_000;
const SLOWEST_CHECK_MS = 15_000;

/**
 * How long to wait before asking again. The gap grows, so a class that launches together sends a
 * few requests per student, not one every second. The server ends the wait after a few minutes at
 * most, and the checks end with it.
 *
 * @param checks - How many checks have been answered so far.
 * @returns The delay before the next check, in milliseconds.
 */
export function nextCheckDelayMs(checks: number): number {
  return Math.min(FIRST_CHECK_MS * 1.5 ** checks, SLOWEST_CHECK_MS);
}

function accessIn(
  contexts: UserContext[] | undefined,
  contextId: string | null,
): CourseAccess | null {
  return contexts?.find((context) => context.id === contextId)?.course_access ?? null;
}

/** What {@link useCourseAccess} returns. */
export interface CourseAccessCheck {
  /** Null when the student is in the course, or when there is nothing to wait for. */
  access: CourseAccess | null;
  /** Asks once more, for a student who was not added in time. */
  checkAgain: () => void;
  /** Whether a check is running. */
  isChecking: boolean;
}

/**
 * Reads the student's access to the current course from the session and, while it is `waiting`,
 * asks again until it changes. When access arrives, what the course opens is loaded first and the
 * session changes after that, so a page never shows "not found" in between.
 *
 * @returns The state, and a way to ask again.
 */
export function useCourseAccess(): CourseAccessCheck {
  const contextId = useCourseContext();
  const queryClient = useQueryClient();
  const { contexts } = useAuth();
  const access = accessIn(contexts, contextId);

  const check = useQuery({
    queryKey: ["course-access", contextId],
    queryFn: async () => {
      const session = await fetchSession();
      if (accessIn(session?.contexts, contextId) === null) {
        await Promise.all(
          ["events", "organizations", "involvement"].map((key) =>
            queryClient.invalidateQueries({ queryKey: [key] }),
          ),
        );
      }
      queryClient.setQueryData(sessionQuery.queryKey, session);
      return null;
    },
    enabled: access === "waiting",
    // The session was read a moment ago, so the first check comes after the first delay.
    initialData: null,
    staleTime: Number.POSITIVE_INFINITY,
    gcTime: 0,
    retry: sessionQuery.retry,
    refetchInterval: ({ state }) =>
      state.status === "success" && nextCheckDelayMs(state.dataUpdateCount),
  });

  return {
    // A check that keeps failing ends the wait too. The student can still ask again.
    access: access && check.isError ? "unavailable" : access,
    checkAgain: () => void check.refetch(),
    isChecking: check.isFetching,
  };
}
