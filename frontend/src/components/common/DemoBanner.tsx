/**
 * Demo mode banner, shown above every page when the server runs in demo mode.
 */

import { readInlinedDemo } from "../../lib/demo";

/**
 * Says the page is a demo and not a production system. It renders nothing outside demo mode.
 *
 * @returns The banner, or null.
 */
export function DemoBanner(): React.ReactElement | null {
  if (!readInlinedDemo()) {
    return null;
  }
  return (
    <div className="print:hidden border-warning/30 border-b bg-warning-bg px-4 py-1.5 text-center text-small font-semibold text-warning-text">
      Demo mode — not for production
    </div>
  );
}
