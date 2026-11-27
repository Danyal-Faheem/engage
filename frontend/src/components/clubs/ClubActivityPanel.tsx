/**
 * Officer-only compact recent activity panel displaying organization audit events.
 */

import type React from "react";
import { useState } from "react";
import { useOrganizationAuditEvents } from "../../hooks/useOrganizations";
import { formatAuditEvent } from "../../lib/audit";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";

/** Props for {@link ClubActivityPanel}. */
export interface ClubActivityPanelProps {
  /** Organization UUID or slug. */
  orgId: string;
}

/**
 * Compact, officer-only audit log list showing recent membership, event, and attendance actions.
 *
 * @param props - Organization identifier.
 * @returns The Recent activity section.
 */
export const ClubActivityPanel: React.FC<ClubActivityPanelProps> = ({ orgId }) => {
  const [page, setPage] = useState(1);
  const { data, isLoading, isError } = useOrganizationAuditEvents(orgId, page);
  const events = data?.results ?? [];

  return (
    <section aria-labelledby="club-activity-heading" data-density="compact">
      <h2 id="club-activity-heading" className="text-heading text-text">
        Recent activity
      </h2>
      {isLoading ? (
        <div role="status" aria-busy="true" className="mt-3 space-y-2">
          <span className="sr-only">Loading recent activity</span>
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-11 w-full" />
        </div>
      ) : isError ? (
        <p role="alert" className="mt-2 text-small text-danger-text">
          Could not load recent activity. Try reloading the page.
        </p>
      ) : events.length > 0 ? (
        <>
          <ul className="mt-2 border-t border-border">
            {events.map((event) => {
              const { summary, actorLabel, dateLabel } = formatAuditEvent(event);
              return (
                <li
                  key={event.id}
                  className="flex min-h-(--row-height) flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-border py-1.5"
                >
                  <span className="min-w-0 break-words text-body text-text">{summary}</span>
                  <span className="shrink-0 text-small text-muted">
                    {actorLabel}
                    {dateLabel && (
                      <>
                        {" · "}
                        <time dateTime={event.at} title={new Date(event.at).toLocaleString()}>
                          {dateLabel}
                        </time>
                      </>
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
          {(data?.previous || data?.next) && (
            <div className="mt-3 flex items-center justify-between gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={!data?.previous}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                Previous
              </Button>
              <span className="text-small text-muted">Page {page}</span>
              <Button
                size="sm"
                variant="outline"
                disabled={!data?.next}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
              </Button>
            </div>
          )}
        </>
      ) : (
        <EmptyState
          variant="inline"
          title="No recent activity."
          description="Membership and event updates appear here."
        />
      )}
    </section>
  );
};
