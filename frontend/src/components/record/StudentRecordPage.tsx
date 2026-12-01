/**
 * "Your involvement record": the student's clubs and checked-in events, grouped by term. The page
 * can be printed or saved as a PDF from the browser, and shared through a link.
 */

import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useInvolvementRecord } from "../../hooks/useRecord";
import { requestErrorMessage } from "../../lib/api";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Skeleton } from "../common/Skeleton";
import { RecordDocument } from "./RecordDocument";
import { RecordShareSection } from "./RecordShareSection";

/**
 * The student's own record page. Print and share controls are hidden when the page is printed.
 *
 * @returns The record page body.
 */
export const StudentRecordPage: React.FC = () => {
  const { data: record, isLoading, isError, error, refetch } = useInvolvementRecord();
  const contextId = useCourseContext() ?? undefined;
  const base = contextId ? `/c/${contextId}` : "";

  let body: React.ReactNode;
  if (isError) {
    body = (
      <Alert
        variant="danger"
        aria-live="assertive"
        title="Could not load your record"
        action={
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            Try again
          </Button>
        }
      >
        {requestErrorMessage(error, "Your record did not load. Try again.")}
      </Alert>
    );
  } else if (isLoading || !record) {
    body = <Skeleton className="h-48 w-full rounded-card" />;
  } else {
    body = <RecordDocument record={record} />;
  }

  return (
    <div className="space-y-8">
      <Link
        to={`${base}/me`}
        className="print:hidden inline-flex min-h-(--control-height-touch) items-center font-semibold text-link underline-offset-4 hover:underline"
      >
        Back to My activity
      </Link>

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-title text-text">Your involvement record</h1>
          <p className="text-body text-muted">
            Clubs you belong to and events you checked in to, by term.
          </p>
        </div>
        <Button variant="outline" className="print:hidden" onClick={() => window.print()}>
          Print or save as PDF
        </Button>
      </div>

      {body}

      <RecordShareSection className="print:hidden" />
    </div>
  );
};
