/**
 * Shown in place of a page when the session check got no answer, offline or while the server is
 * down.
 */

import { TriangleAlert } from "lucide-react";
import type React from "react";
import { useEffect } from "react";
import { useAuth } from "../../hooks/useAuth";
import { useBrand } from "../../hooks/useBrand";
import { Button } from "./Button";

/**
 * Says that the server cannot be reached and offers another try. It also tries again by itself when
 * the browser reports it is back online.
 *
 * @returns Left-aligned notice panel.
 */
export const UnreachablePage: React.FC = () => {
  const { isFetching, refetch } = useAuth();
  const brand = useBrand();

  // TanStack Query assumes it starts online, so it ignores the `online` event of an app that was
  // opened offline. Listen for it here.
  useEffect(() => {
    const retry = () => void refetch();
    window.addEventListener("online", retry);
    return () => window.removeEventListener("online", retry);
  }, [refetch]);

  return (
    <div className="max-w-xl space-y-4 rounded-card border border-warning/30 bg-warning-bg p-6 text-warning-text">
      <div className="flex items-start gap-3">
        <TriangleAlert className="mt-1 size-5 shrink-0" aria-hidden="true" />
        <div role="alert" className="min-w-0 space-y-1">
          <h1 className="text-title">Can't reach {brand.name}</h1>
          {/* Two lines on a phone, so the button stays put when the shorter text shows. */}
          <p className="min-h-12 text-body sm:min-h-0">
            {isFetching ? "Trying again..." : "Check your connection and try again."}
          </p>
        </div>
      </div>
      <Button onClick={() => void refetch()} isLoading={isFetching} className="w-full sm:w-auto">
        Try again
      </Button>
    </div>
  );
};
