/**
 * Clock hook for UI that changes with time, such as the check-in window.
 */

import { useEffect, useState } from "react";

/**
 * Returns the current time and refreshes it on an interval, so labels such as "Check-in opens
 * 5:30 PM" flip to an action without a page reload.
 *
 * @param intervalMs - Refresh period in milliseconds. Defaults to 30 seconds.
 * @returns The current instant, updated every `intervalMs`.
 */
export function useNow(intervalMs = 30_000): Date {
  const [now, setNow] = useState<Date>(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}
