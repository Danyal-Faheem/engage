/**
 * Officer-only member roster with Active and Removed views.
 */

import { RotateCcw, UserMinus } from "lucide-react";
import type React from "react";
import { useState } from "react";
import type { PublicMember } from "../../types";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";
import { Tabs, tabPanelProps } from "../common/Tabs";
import { getMemberName } from "./memberName";

/** Props for {@link ClubMembersPanel}. */
export interface ClubMembersPanelProps {
  /** Active members who are not officers. */
  active: PublicMember[];
  removed: PublicMember[] | undefined;
  isLoadingRemoved: boolean;
  /** Id of the member being changed, to show a spinner on their button only. */
  updatingId: string | null;
  onUpdate: (member: PublicMember, action: "remove" | "restore") => void;
  /** Starts an officer appointment for a member. Leave out when the viewer may not appoint. */
  onMakeOfficer?: (member: PublicMember) => void;
}

/**
 * Roster of regular members with Make officer and Remove, and a Removed view with Restore. Officers
 * are listed separately, on the Overview tab and with the officer positions.
 *
 * @param props - The two member lists and the change handler.
 * @returns The Members tab panel content.
 */
export const ClubMembersPanel: React.FC<ClubMembersPanelProps> = ({
  active,
  removed,
  isLoadingRemoved,
  updatingId,
  onUpdate,
  onMakeOfficer,
}) => {
  const [view, setView] = useState<"active" | "removed">("active");
  const people = view === "active" ? active : (removed ?? []);

  return (
    <section aria-labelledby="club-roster-heading" data-density="compact">
      <h2 id="club-roster-heading" className="text-heading text-text">
        Member roster
      </h2>
      <Tabs
        label="Roster view"
        idPrefix="roster"
        value={view}
        onChange={(id) => setView(id === "removed" ? "removed" : "active")}
        tabs={[
          { id: "active", label: `Active (${active.length})` },
          { id: "removed", label: `Removed (${removed?.length ?? 0})` },
        ]}
        className="mt-2"
      />
      <div {...tabPanelProps("roster", view)}>
        {view === "removed" && isLoadingRemoved ? (
          <div role="status" aria-busy="true" className="mt-3 space-y-2">
            <span className="sr-only">Loading removed members</span>
            <Skeleton className="h-11 w-full" />
            <Skeleton className="h-11 w-full" />
          </div>
        ) : people.length > 0 ? (
          <ul>
            {people.map((member) => {
              const name = getMemberName(member);
              const isUpdating = updatingId === member.id;
              return (
                <li
                  key={member.id}
                  className="flex min-h-(--row-height) flex-wrap items-center justify-between gap-x-3 border-b border-border py-1"
                >
                  <span className="min-w-0 flex-1 basis-32">
                    <span className="block truncate text-body text-text">{name}</span>
                    {member.has_signed_in === false && (
                      <span className="block text-small text-muted">Not signed in yet</span>
                    )}
                  </span>
                  {view === "active" ? (
                    <div className="flex items-center gap-2">
                      {onMakeOfficer && (
                        <Button
                          size="sm"
                          variant="tertiary"
                          onClick={() => onMakeOfficer(member)}
                          aria-label={`Make officer: ${name}`}
                        >
                          Make officer
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="tertiary"
                        isLoading={isUpdating}
                        onClick={() => onUpdate(member, "remove")}
                        aria-label={`Remove ${name}`}
                      >
                        <UserMinus className="size-4" aria-hidden="true" />
                        <span>Remove</span>
                      </Button>
                    </div>
                  ) : (
                    <Button
                      size="sm"
                      variant="outline"
                      isLoading={isUpdating}
                      onClick={() => onUpdate(member, "restore")}
                      aria-label={`Restore ${name}`}
                    >
                      <RotateCcw className="size-4" aria-hidden="true" />
                      <span>Restore</span>
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <EmptyState
            variant="inline"
            title={view === "active" ? "No active members." : "No removed members."}
            description={
              view === "active" ? "People who join appear here." : "Removed people appear here."
            }
          />
        )}
      </div>
    </section>
  );
};
