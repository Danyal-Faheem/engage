/**
 * Staff queue at /manage/flagged-content: updates, events and clubs that members reported, with
 * their open reports. Staff dismiss the reports, remove an update or event, or mark a club actioned
 * with a note. Compact table, because this is dense staff data.
 */

import type React from "react";
import { useId, useState } from "react";
import { Link } from "react-router-dom";
import { useContentReportQueue, useResolveContentReport } from "../../hooks/useContentReports";
import {
  reasonSummary,
  resolveActionsFor,
  resolveConsequence,
  resolveNeedsNote,
  targetNoun,
  targetStateLabel,
} from "../../lib/contentReports";
import type { ContentReportAction, ContentReportQueueItem } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { EmptyState } from "../common/EmptyState";
import { controlClassName, FormField } from "../common/FormField";
import { Modal } from "../common/Modal";

/** A pending staff decision: which item, and which action on it. */
interface PendingAction {
  item: ContentReportQueueItem;
  action: ContentReportAction;
}

/**
 * Button label for the confirmation sheet's final step.
 *
 * @param action - The chosen action.
 * @returns The confirm label.
 */
function confirmLabel(action: ContentReportAction): string {
  if (action === "remove_content") return "Remove content";
  if (action === "actioned") return "Mark actioned";
  return "Dismiss reports";
}

/**
 * Capitalizes the first letter of a word for a table cell.
 *
 * @param word - Lowercase word.
 * @returns The word with its first letter capitalized.
 */
function capitalize(word: string): string {
  return word.charAt(0).toUpperCase() + word.slice(1);
}

/**
 * Staff queue of reported items. Each row offers its actions; each action asks for a note first.
 *
 * @returns The queue page.
 */
export const ContentReportQueuePage: React.FC = () => {
  const queue = useContentReportQueue(true);
  const resolve = useResolveContentReport();
  const noteId = useId();
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState<string | null>(null);

  const closePending = () => {
    resolve.reset();
    setPending(null);
    setNote("");
    setNoteError(null);
  };

  // A refused resolution means the row was stale. Close the dialog so the same report id is not
  // sent again. The page keeps the message, and the queue reloads behind it.
  const closeAfterRefusal = () => {
    setPending(null);
    setNote("");
    setNoteError(null);
  };

  const confirm = () => {
    if (!pending) return;
    const text = note.trim();
    if (resolveNeedsNote(pending.action) && !text) {
      setNoteError("Say what you did about this club.");
      return;
    }
    resolve.mutate(
      { reportId: pending.item.latest_report_id, action: pending.action, note: text },
      { onSuccess: closePending, onError: closeAfterRefusal },
    );
  };

  const isBusy = (id: string) => resolve.isPending && resolve.variables?.reportId === id;

  const columns: DataTableColumn<ContentReportQueueItem>[] = [
    {
      key: "item",
      header: "Item",
      rowHeader: true,
      sortValue: (row) => row.target_title,
      cell: (row) => (
        <div className="min-w-0 space-y-0.5">
          {row.target_path ? (
            <Link to={row.target_path} className="break-words text-link hover:underline">
              {row.target_title}
            </Link>
          ) : (
            <span className="break-words text-text">{row.target_title}</span>
          )}
          <span className="block text-small text-muted">{targetStateLabel(row.target_state)}</span>
        </div>
      ),
    },
    {
      key: "type",
      header: "Type",
      sortValue: (row) => row.target_type,
      cell: (row) => capitalize(targetNoun(row.target_type)),
    },
    {
      key: "reports",
      header: "Open reports",
      sortValue: (row) => row.open_count,
      cell: (row) => (
        <div className="space-y-0.5">
          <span className="text-body text-text">{row.open_count}</span>
          <span className="block text-small text-muted">{reasonSummary(row.reason_counts)}</span>
        </div>
      ),
    },
    {
      key: "details",
      header: "Latest details",
      cell: (row) => (
        <span className="block max-w-[28rem] break-words text-small text-text">
          {row.latest_details || "No details given"}
        </span>
      ),
    },
    {
      key: "actions",
      header: "Actions",
      isAction: true,
      cell: (row) => (
        <div className="flex flex-wrap gap-2">
          {resolveActionsFor(row.target_type).map((option) => (
            <Button
              key={option.value}
              size="sm"
              variant={option.value === "remove_content" ? "danger" : "outline"}
              disabled={resolve.isPending}
              isLoading={isBusy(row.latest_report_id) && pending?.action === option.value}
              onClick={() => {
                resolve.reset();
                setPending({ item: row, action: option.value });
              }}
            >
              {option.label}
            </Button>
          ))}
        </div>
      ),
    },
  ];

  const needsNote = pending !== null && resolveNeedsNote(pending.action);

  return (
    <div className="space-y-6 py-6">
      <header className="space-y-2">
        <h1 className="text-title text-text">Flagged content</h1>
        <p className="text-body text-muted">
          Updates, events and clubs that members reported. Dismiss the reports, or act on the item.
          Reporters are told the outcome, but not who reviewed it.
        </p>
      </header>

      {queue.isPending && <p className="text-body text-muted">Loading reports…</p>}
      {queue.isError && (
        <Alert variant="danger">The queue could not load. Refresh the page to try again.</Alert>
      )}
      {resolve.isError && pending === null && (
        <Alert variant="danger">{resolve.error.message}</Alert>
      )}
      {queue.data && queue.data.length === 0 && (
        <EmptyState
          title="No open reports"
          description="Reports from members appear here until staff handle them."
        />
      )}
      {queue.data && queue.data.length > 0 && (
        <DataTable
          caption="Items with open reports"
          columns={columns}
          rows={queue.data}
          rowKey={(row) => row.latest_report_id}
        />
      )}

      <Modal
        isOpen={pending !== null}
        onClose={closePending}
        title={pending ? confirmLabel(pending.action) : ""}
        subtitle={pending?.item.target_title}
        maxWidth="sm"
      >
        {pending && (
          <div className="space-y-4">
            <p className="text-body text-text">
              {resolveConsequence(pending.item.target_type, pending.action)}
            </p>
            <FormField
              id={noteId}
              label={needsNote ? "What did you do? (required)" : "Note for the record (optional)"}
              hint="Only campus staff see this note."
              error={noteError ?? undefined}
            >
              {(a11y) => (
                <textarea
                  {...a11y}
                  rows={3}
                  value={note}
                  onChange={(event) => {
                    setNote(event.target.value);
                    setNoteError(null);
                  }}
                  className={controlClassName}
                />
              )}
            </FormField>
            {resolve.isError && <Alert variant="danger">{resolve.error.message}</Alert>}
            <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
              <Button variant="outline" onClick={closePending}>
                Cancel
              </Button>
              <Button
                variant={pending.action === "remove_content" ? "danger" : "primary"}
                isLoading={resolve.isPending}
                onClick={confirm}
              >
                {confirmLabel(pending.action)}
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
};
