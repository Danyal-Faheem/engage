/**
 * Staff review queue at /manage/event-review: events officers submitted and that wait for a
 * decision. Staff approve them, which publishes them, or send them back with a note for the
 * officers. Compact table, because this is dense staff data.
 */

import type React from "react";
import { useId, useState } from "react";
import { Link } from "react-router-dom";
import { useEventReviewQueue, useReviewEvent } from "../../hooks/useEvents";
import { joinNames } from "../../lib/eventReview";
import { formatEventTimeRange } from "../../lib/eventTime";
import type { EventReviewQueueItem } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { EmptyState } from "../common/EmptyState";
import { controlClassName, FormField } from "../common/FormField";
import { Modal } from "../common/Modal";

/**
 * Staff review screen. Each row offers Approve, which publishes at once, and Request changes,
 * which asks for a note first.
 *
 * @returns The review queue page.
 */
export const EventReviewPage: React.FC = () => {
  const queue = useEventReviewQueue();
  const review = useReviewEvent();
  const commentId = useId();
  const [changing, setChanging] = useState<EventReviewQueueItem | null>(null);
  const [comment, setComment] = useState("");
  const [commentError, setCommentError] = useState<string | null>(null);

  const closeChanges = () => {
    review.reset();
    setChanging(null);
    setComment("");
    setCommentError(null);
  };

  // Each decision carries the version the row showed, so the server refuses one made on stale data.
  const approve = (item: EventReviewQueueItem) => {
    review.mutate({
      eventId: item.id,
      body: { decision: "approved", comment: "", expected_updated_at: item.updated_at },
    });
  };

  const sendBack = () => {
    if (!changing) return;
    const text = comment.trim();
    if (!text) {
      setCommentError("Say what the officers need to change.");
      return;
    }
    review.mutate(
      {
        eventId: changing.id,
        body: {
          decision: "changes_requested",
          comment: text,
          expected_updated_at: changing.updated_at,
        },
      },
      { onSuccess: closeChanges },
    );
  };

  const isBusy = (id: string) => review.isPending && review.variables?.eventId === id;

  const columns: DataTableColumn<EventReviewQueueItem>[] = [
    {
      key: "event",
      header: "Event",
      rowHeader: true,
      sortValue: (row) => row.title,
      cell: (row) => (
        <Link to={`/events/${row.id}`} className="text-link hover:underline">
          {row.title}
        </Link>
      ),
    },
    {
      key: "club",
      header: "Club",
      sortValue: (row) => row.organization.name,
      // Co-hosts are named so the reviewer sees the full reach of the event.
      cell: (row) =>
        row.co_hosts.length > 0
          ? `${row.organization.name} with ${joinNames(row.co_hosts.map((club) => club.name))}`
          : row.organization.name,
    },
    {
      key: "when",
      header: "When",
      cell: (row) => formatEventTimeRange(row.starts_at, row.ends_at, row.timezone),
    },
    {
      key: "audience",
      header: "Audience",
      cell: (row) => (row.audience === "campus" ? "Campus" : "Members only"),
    },
    {
      key: "decision",
      header: "Decision",
      isAction: true,
      cell: (row) => (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="primary"
            disabled={review.isPending}
            isLoading={isBusy(row.id)}
            onClick={() => approve(row)}
          >
            Approve
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={review.isPending}
            onClick={() => setChanging(row)}
          >
            Request changes
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-6 py-6">
      <header className="space-y-2">
        <h1 className="text-title text-text">Event review</h1>
        <p className="text-body text-muted">
          Events officers submitted. Approve one to publish it now, or request changes to send it
          back with a note.
        </p>
      </header>

      {review.isError && !changing && <Alert variant="danger">{review.error.message}</Alert>}

      {queue.isPending && <p className="text-body text-muted">Loading events…</p>}
      {queue.isError && (
        <Alert variant="danger">
          The review queue could not load. Refresh the page to try again.
        </Alert>
      )}
      {queue.data && queue.data.length === 0 && (
        <EmptyState
          title="Nothing is waiting for review"
          description="Events that officers submit for approval appear here."
        />
      )}
      {queue.data && queue.data.length > 0 && (
        <DataTable
          caption="Events waiting for review"
          columns={columns}
          rows={queue.data}
          rowKey={(row) => row.id}
        />
      )}

      <Modal
        isOpen={changing !== null}
        onClose={closeChanges}
        title="Request changes"
        subtitle={changing?.title}
        maxWidth="sm"
      >
        <div className="space-y-4">
          <FormField
            id={commentId}
            label="What should the officers change?"
            hint="They see this note on the event. Say what to fix so they can act on it."
            error={commentError ?? undefined}
          >
            {(a11y) => (
              <textarea
                {...a11y}
                rows={4}
                value={comment}
                onChange={(event) => {
                  setComment(event.target.value);
                  setCommentError(null);
                }}
                className={controlClassName}
              />
            )}
          </FormField>
          {review.isError && changing && <Alert variant="danger">{review.error.message}</Alert>}
          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={closeChanges}>
              Cancel
            </Button>
            <Button variant="primary" isLoading={review.isPending} onClick={sendBack}>
              Send back to officers
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
};
