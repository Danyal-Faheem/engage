/**
 * Staff queue for club applications and renewals at /manage/club-reviews. Staff approve, send
 * back or decline each one. A change or a decline needs a comment, which the person who sent it
 * reads.
 */

import type React from "react";
import { useState } from "react";
import {
  useClubApplicationQueue,
  useClubRenewalQueue,
  useReviewClubApplication,
  useReviewClubRenewal,
} from "../../hooks/useClubRegistration";
import { requestErrorMessage } from "../../lib/api";
import { reviewNeedsComment } from "../../lib/clubRegistration";
import { organizationCategoryLabel } from "../../lib/labels";
import type { ClubApplication, ClubRenewal } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { EmptyState } from "../common/EmptyState";
import { controlClassName } from "../common/FormField";
import { Skeleton } from "../common/Skeleton";

/** A decision waiting for its comment, shown in one panel above the tables. */
interface PendingDecision {
  kind: "application" | "renewal";
  id: string;
  name: string;
  decision: "request_changes" | "decline";
}

/**
 * Format a timestamp as a short campus date for the queue.
 *
 * @param iso - The ISO timestamp from the API, or null.
 * @returns A date such as "Jan 20, 2027", or an empty string.
 */
function shortDate(iso: string | null): string {
  if (!iso) {
    return "";
  }
  const day = new Date(iso);
  return Number.isNaN(day.getTime())
    ? ""
    : day.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

/**
 * The staff review queue page.
 *
 * @returns The page with the applications and renewals tables.
 */
export const ClubReviewQueuePage: React.FC = () => {
  const applications = useClubApplicationQueue();
  const renewals = useClubRenewalQueue();
  const reviewApplication = useReviewClubApplication();
  const reviewRenewal = useReviewClubRenewal();
  const [pending, setPending] = useState<PendingDecision | null>(null);
  const [comment, setComment] = useState("");

  const applicationRows = applications.data?.results ?? [];
  const renewalRows = renewals.data?.results ?? [];
  const busy = reviewApplication.isPending || reviewRenewal.isPending;
  const failure = reviewApplication.error ?? reviewRenewal.error;

  const decide = (
    kind: PendingDecision["kind"],
    id: string,
    decision: "approve" | "request_changes" | "decline",
    comments: string,
  ) => {
    const done = () => {
      setPending(null);
      setComment("");
    };
    if (kind === "application") {
      reviewApplication.mutate({ id, data: { decision, comment: comments } }, { onSuccess: done });
    } else {
      const renewalDecision = decision === "approve" ? "approve" : "decline";
      reviewRenewal.mutate(
        { id, data: { decision: renewalDecision, comment: comments } },
        { onSuccess: done },
      );
    }
  };

  const choose = (
    kind: PendingDecision["kind"],
    id: string,
    name: string,
    decision: "approve" | "request_changes" | "decline",
  ) => {
    if (decision === "approve") {
      decide(kind, id, "approve", "");
      return;
    }
    setPending({ kind, id, name, decision });
    setComment("");
  };

  const applicationColumns: DataTableColumn<ClubApplication>[] = [
    {
      key: "club",
      header: "Club",
      rowHeader: true,
      cell: (row) => (
        <span className="block">
          <span className="block font-semibold text-text">{row.proposed_name}</span>
          <span className="block text-small text-muted">
            {organizationCategoryLabel(row.category)}
          </span>
        </span>
      ),
    },
    {
      key: "founders",
      header: "Founders",
      cell: (row) => `${row.confirmed_founder_count} of ${row.minimum_founders} confirmed`,
    },
    {
      key: "sent",
      header: "Sent",
      cell: (row) => shortDate(row.submitted_at),
    },
    {
      key: "actions",
      header: "Decision",
      isAction: true,
      cell: (row) => (
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            size="sm"
            variant="primary"
            disabled={busy}
            onClick={() => choose("application", row.id, row.proposed_name, "approve")}
          >
            Approve {row.proposed_name}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() => choose("application", row.id, row.proposed_name, "request_changes")}
          >
            Ask for changes
          </Button>
          <Button
            type="button"
            size="sm"
            variant="danger"
            disabled={busy}
            onClick={() => choose("application", row.id, row.proposed_name, "decline")}
          >
            Decline
          </Button>
        </div>
      ),
    },
  ];

  const renewalColumns: DataTableColumn<ClubRenewal>[] = [
    {
      key: "club",
      header: "Club",
      rowHeader: true,
      cell: (row) => row.organization.name,
    },
    {
      key: "term",
      header: "Term",
      cell: (row) => row.term.name,
    },
    {
      key: "sent",
      header: "Sent",
      cell: (row) => shortDate(row.submitted_at),
    },
    {
      key: "actions",
      header: "Decision",
      isAction: true,
      cell: (row) => (
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            size="sm"
            variant="primary"
            disabled={busy}
            onClick={() => choose("renewal", row.id, row.organization.name, "approve")}
          >
            Approve {row.organization.name}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="danger"
            disabled={busy}
            onClick={() => choose("renewal", row.id, row.organization.name, "decline")}
          >
            Decline
          </Button>
        </div>
      ),
    },
  ];

  const commentRequired = pending ? reviewNeedsComment(pending.decision) : false;
  const canSend = !busy && (!commentRequired || comment.trim().length > 0);

  return (
    <div className="space-y-8">
      <div className="space-y-2">
        <h1 className="text-title text-text">Club applications and renewals</h1>
        <p className="text-body text-muted">
          Approve, ask for changes or decline each one. A change or a decline needs a comment that
          the person who sent it can read.
        </p>
      </div>

      {failure ? (
        <Alert variant="danger" title="That decision was not saved">
          {requestErrorMessage(failure)}
        </Alert>
      ) : null}

      {pending ? (
        <section
          aria-labelledby="pending-decision-heading"
          className="space-y-3 rounded-card border border-border bg-surface p-4"
        >
          <h2 id="pending-decision-heading" className="text-heading text-text">
            {pending.decision === "request_changes"
              ? `Ask for changes to ${pending.name}`
              : `Decline ${pending.name}`}
          </h2>
          <label className="block space-y-1">
            <span className="text-small font-semibold text-text">
              Comment for the person who sent it
            </span>
            <textarea
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              rows={3}
              maxLength={2000}
              required={commentRequired}
              className={controlClassName}
            />
          </label>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant={pending.decision === "decline" ? "danger" : "primary"}
              disabled={!canSend}
              onClick={() => decide(pending.kind, pending.id, pending.decision, comment.trim())}
            >
              {pending.decision === "request_changes" ? "Send request" : "Decline"}
            </Button>
            <Button type="button" variant="secondary" onClick={() => setPending(null)}>
              Cancel
            </Button>
          </div>
        </section>
      ) : null}

      <section aria-labelledby="applications-heading" className="space-y-3">
        <h2 id="applications-heading" className="text-heading text-text">
          New clubs waiting for review
        </h2>
        {applications.isLoading ? (
          <Skeleton className="h-40 w-full rounded-card" />
        ) : (
          <DataTable
            caption="Club applications waiting for review"
            columns={applicationColumns}
            rows={applicationRows}
            rowKey={(row) => row.id}
            empty={
              <EmptyState
                variant="inline"
                title="No applications are waiting"
                description="New club applications appear here once founders have confirmed them and they are sent for review."
              />
            }
          />
        )}
      </section>

      <section aria-labelledby="renewals-heading" className="space-y-3">
        <h2 id="renewals-heading" className="text-heading text-text">
          Renewals waiting for review
        </h2>
        {renewals.isLoading ? (
          <Skeleton className="h-40 w-full rounded-card" />
        ) : (
          <DataTable
            caption="Club renewals waiting for review"
            columns={renewalColumns}
            rows={renewalRows}
            rowKey={(row) => row.id}
            empty={
              <EmptyState
                variant="inline"
                title="No renewals are waiting"
                description="Renewals appear here once a club's officers send them."
              />
            }
          />
        )}
      </section>
    </div>
  );
};
