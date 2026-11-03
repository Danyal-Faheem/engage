/**
 * Officer-only list of people waiting to join a club that approves its members.
 */

import { Check, X } from "lucide-react";
import type React from "react";
import type { PublicMember } from "../../types";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";
import { getMemberName } from "./memberName";

/** Props for {@link ClubRequestsPanel}. */
export interface ClubRequestsPanelProps {
  requests: PublicMember[] | undefined;
  isLoading: boolean;
  /** Id of the request being decided, to show a spinner on its buttons only. */
  updatingId: string | null;
  onDecide: (member: PublicMember, action: "approve" | "decline") => void;
}

/**
 * Join requests with Approve and Decline per person. The buttons keep their long accessible
 * names ("Approve request from Jane Student") so several rows stay distinguishable.
 *
 * @param props - Requests, loading state and the decision handler.
 * @returns The Requests tab panel content.
 */
export const ClubRequestsPanel: React.FC<ClubRequestsPanelProps> = ({
  requests,
  isLoading,
  updatingId,
  onDecide,
}) => (
  <section aria-labelledby="club-requests-heading" data-density="compact">
    <h2 id="club-requests-heading" className="text-heading text-text">
      Join requests
    </h2>
    {isLoading ? (
      <div role="status" aria-busy="true" className="mt-3 space-y-2">
        <span className="sr-only">Loading requests</span>
        <Skeleton className="h-11 w-full" />
        <Skeleton className="h-11 w-full" />
      </div>
    ) : requests && requests.length > 0 ? (
      <ul className="mt-2 border-t border-border">
        {requests.map((member) => {
          const name = getMemberName(member);
          const isUpdating = updatingId === member.id;
          return (
            <li
              key={member.id}
              className="flex min-h-(--row-height) flex-wrap items-center gap-x-3 gap-y-2 border-b border-border py-2"
            >
              <div className="min-w-0 flex-1 basis-40">
                <p className="truncate text-subheading text-text">{name}</p>
                <p className="text-small text-muted">
                  Requested {new Date(member.created_at).toLocaleDateString()}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="tertiary"
                  isLoading={isUpdating}
                  onClick={() => onDecide(member, "decline")}
                  aria-label={`Decline request from ${name}`}
                >
                  <X className="size-4" aria-hidden="true" />
                  <span>Decline</span>
                </Button>
                <Button
                  variant="secondary"
                  isLoading={isUpdating}
                  onClick={() => onDecide(member, "approve")}
                  aria-label={`Approve request from ${name}`}
                >
                  <Check className="size-4" aria-hidden="true" />
                  <span>Approve</span>
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
    ) : (
      <EmptyState
        variant="inline"
        title="No pending requests."
        description="New requests to join appear here."
      />
    )}
  </section>
);
