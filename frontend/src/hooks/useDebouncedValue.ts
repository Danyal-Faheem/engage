/**
 * A small hook that delays a changing value, so a search box does not query on every keystroke.
 */

import { useEffect, useState } from "react";

/**
 * Returns the value once it has stopped changing for `delayMs` milliseconds.
 *
 * @param value - The value that changes as the student types.
 * @param delayMs - How long the value must stay the same before it is returned.
 * @returns The debounced value.
 */
export function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);

  return debounced;
}
