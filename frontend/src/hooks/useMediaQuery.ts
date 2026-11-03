import { useSyncExternalStore } from "react";

/**
 * Subscribes to a CSS media query and re-renders when it starts or stops matching.
 *
 * @param query - A media query such as `(max-width: 639px)`.
 * @returns Whether the query currently matches (false when `matchMedia` is unavailable).
 */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (notify) => {
      const list = window.matchMedia(query);
      list.addEventListener("change", notify);
      return () => list.removeEventListener("change", notify);
    },
    () => window.matchMedia(query).matches,
    () => false,
  );
}
