/**
 * React context for active LTI course context identifier.
 */

import { createContext, useContext } from "react";

export const CourseContext = createContext<string | null>(null);

/**
 * Access the active course context identifier if inside /c/:contextId route.
 *
 * @returns Active course context ID or null if in global campus mode.
 */
export function useCourseContext(): string | null {
  return useContext(CourseContext);
}
