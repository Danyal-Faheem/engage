/**
 * The public page for a shared record, at /record/:token. It needs no sign-in and has no navigation
 * or controls. An expired, revoked or unknown link shows one message, so the page does not reveal
 * which of those it was.
 */

import type React from "react";
import { useEffect } from "react";
import { useParams } from "react-router-dom";
import { usePublicInvolvementRecord } from "../../hooks/useRecord";
import { ApiError, requestErrorMessage } from "../../lib/api";
import { sharedByLabel } from "../../lib/record";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Skeleton } from "../common/Skeleton";
import { RecordDocument } from "./RecordDocument";

/**
 * Asks search engines not to index the page while it is mounted.
 */
function useNoIndex(): void {
  useEffect(() => {
    const meta = document.createElement("meta");
    meta.name = "robots";
    meta.content = "noindex, nofollow";
    document.head.appendChild(meta);
    return () => meta.remove();
  }, []);
}

/**
 * The shared record, or the one message for a link that is not live.
 *
 * @returns The public record page.
 */
export const PublicRecordPage: React.FC = () => {
  const { token = "" } = useParams<{ token: string }>();
  const { data: record, isLoading, isError, error, refetch } = usePublicInvolvementRecord(token);
  useNoIndex();

  let body: React.ReactNode;
  if (isLoading) {
    body = <Skeleton className="h-48 w-full rounded-card" />;
  } else if (isError && error instanceof ApiError && error.status === 404) {
    body = (
      <section className="space-y-2">
        <h1 className="text-title text-text">This record link is not available</h1>
        <p className="text-body text-muted">
          It may have expired or been turned off. Ask the student for a new link.
        </p>
      </section>
    );
  } else if (isError || !record) {
    body = (
      <Alert
        variant="danger"
        aria-live="assertive"
        title="This record could not be loaded"
        action={
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            Try again
          </Button>
        }
      >
        {requestErrorMessage(error, "Try again in a moment.")}
      </Alert>
    );
  } else {
    body = (
      <>
        <header className="space-y-1">
          <p className="text-small text-muted">{record.campus_name}</p>
          <h1 className="text-title text-text">Involvement record</h1>
          <p className="text-body text-text">
            {sharedByLabel(record.display_name, record.expires_on)}
          </p>
        </header>
        <RecordDocument record={record} />
      </>
    );
  }

  return (
    <div className="min-h-screen bg-surface-subtle text-text antialiased">
      <main className="mx-auto max-w-3xl space-y-8 px-4 py-8 sm:px-6">{body}</main>
    </div>
  );
};
