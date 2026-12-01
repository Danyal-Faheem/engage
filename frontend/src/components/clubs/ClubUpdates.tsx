/**
 * The Updates section of a club or course space profile. It shows the latest few updates, with
 * "See all" to expand the list. Officers and campus staff also post, edit and remove updates here.
 */

import type React from "react";
import { useState } from "react";
import { useAnnouncements, useRemoveAnnouncement } from "../../hooks/useAnnouncements";
import { requestErrorMessage } from "../../lib/api";
import type { Announcement, Organization } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { LinkedText } from "../common/LinkedText";
import { Skeleton } from "../common/Skeleton";
import { ReportContentModal } from "../moderation/ReportContentModal";
import { AnnouncementComposeModal } from "./AnnouncementComposeModal";

/** Updates shown before "See all". */
const PREVIEW_COUNT = 3;

/** Props for {@link ClubUpdates}. */
export interface ClubUpdatesProps {
  /** The club or course space whose updates are shown. */
  organization: Organization;
  /** True for officers and campus staff, who may post, edit and remove updates. */
  canManage: boolean;
}

/**
 * Formats an update's posting time as a short, local date.
 *
 * @param iso - ISO timestamp from the API.
 * @returns A medium-length date in the viewer's locale.
 */
function formatPostedDate(iso: string | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });
}

/**
 * Overview section listing a space's updates, newest first.
 *
 * @param props - The space and whether the viewer manages it.
 * @returns The Updates section.
 */
export const ClubUpdates: React.FC<ClubUpdatesProps> = ({ organization, canManage }) => {
  const { data: updates, isLoading, isError } = useAnnouncements(organization.id);
  const removeMutation = useRemoveAnnouncement(organization.id);
  const [expanded, setExpanded] = useState(false);
  // null: sheet closed. "new": posting. An announcement: editing that one.
  const [composer, setComposer] = useState<Announcement | "new" | null>(null);
  // The update a member is reporting. Every viewer who can see an update may report it.
  const [reporting, setReporting] = useState<Announcement | null>(null);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [removeError, setRemoveError] = useState<string | null>(null);

  const feed = updates ?? [];
  const visible = expanded ? feed : feed.slice(0, PREVIEW_COUNT);

  /**
   * Removes an update after the officer has confirmed it.
   *
   * @param id - Announcement id.
   */
  const handleRemove = (id: string) => {
    setRemoveError(null);
    removeMutation.mutate(id, {
      onSuccess: () => setConfirmingId(null),
      onError: (error) =>
        setRemoveError(requestErrorMessage(error, "The update was not removed. Try again.")),
    });
  };

  return (
    <section aria-labelledby="club-updates-heading" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="club-updates-heading" className="text-heading text-text">
          Updates
        </h2>
        {canManage && (
          <Button variant="primary" onClick={() => setComposer("new")}>
            Post update
          </Button>
        )}
      </div>

      {isLoading ? (
        <div role="status" aria-busy="true" className="space-y-2">
          <span className="sr-only">Loading updates</span>
          <Skeleton className="h-16 w-full" />
        </div>
      ) : isError ? (
        <Alert variant="danger">Updates did not load. Refresh the page to try again.</Alert>
      ) : feed.length === 0 ? (
        <EmptyState
          variant="inline"
          title="No updates yet."
          description={
            canManage
              ? "Post an update to tell members what is happening."
              : "Updates from this club appear here."
          }
        />
      ) : (
        <>
          <ul className="divide-y divide-border border-t border-border">
            {visible.map((update) => (
              <li key={update.id} className="py-4">
                <article aria-labelledby={`update-${update.id}-title`} className="space-y-2">
                  <h3
                    id={`update-${update.id}-title`}
                    className="break-words text-subheading text-text"
                  >
                    {update.title}
                  </h3>
                  <p className="whitespace-pre-line break-words text-body text-text">
                    <LinkedText text={update.body} />
                  </p>
                  <p className="text-small text-muted">
                    {update.author_name ? `Posted by ${update.author_name}` : "Posted"} on{" "}
                    {formatPostedDate(update.published_at)}
                    {update.edited_at ? " · Edited" : ""}
                    {update.audience === "officers" ? " · Officers only" : ""}
                    {update.hidden_pending_review
                      ? " · Hidden from members while staff review reports"
                      : ""}
                  </p>

                  {confirmingId === update.id ? (
                    <section
                      aria-label={`Remove "${update.title}"`}
                      className="space-y-3 rounded-control border border-border p-3"
                    >
                      <p className="text-body text-text">
                        Remove this update? Members will no longer see it, and it leaves their
                        inbox.
                      </p>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          variant="danger"
                          size="sm"
                          isLoading={removeMutation.isPending}
                          onClick={() => handleRemove(update.id)}
                        >
                          Remove update
                        </Button>
                        <Button variant="outline" size="sm" onClick={() => setConfirmingId(null)}>
                          Keep update
                        </Button>
                      </div>
                    </section>
                  ) : (
                    <div className="flex flex-wrap gap-2">
                      {update.can_edit && (
                        <Button variant="outline" size="sm" onClick={() => setComposer(update)}>
                          Edit
                        </Button>
                      )}
                      {update.can_remove && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => {
                            setRemoveError(null);
                            setConfirmingId(update.id);
                          }}
                        >
                          Remove
                        </Button>
                      )}
                      <Button
                        variant="tertiary"
                        size="sm"
                        aria-label="Report this update"
                        onClick={() => setReporting(update)}
                      >
                        Report
                      </Button>
                    </div>
                  )}
                </article>
              </li>
            ))}
          </ul>

          {removeError && <Alert variant="danger">{removeError}</Alert>}

          {feed.length > PREVIEW_COUNT && (
            <Button
              variant="tertiary"
              aria-expanded={expanded}
              onClick={() => setExpanded((open) => !open)}
            >
              {expanded ? "Show fewer updates" : `See all ${feed.length} updates`}
            </Button>
          )}
        </>
      )}

      <ReportContentModal
        isOpen={reporting !== null}
        onClose={() => setReporting(null)}
        targetType="announcement"
        targetId={reporting?.id ?? ""}
        targetTitle={reporting?.title ?? ""}
      />

      {composer && (
        <AnnouncementComposeModal
          key={composer === "new" ? "new" : composer.id}
          organization={organization}
          announcement={composer === "new" ? null : composer}
          onClose={() => setComposer(null)}
        />
      )}
    </section>
  );
};
