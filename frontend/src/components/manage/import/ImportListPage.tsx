/**
 * Staff page at /manage/import: every import with where it stands, newest first, and the officer
 * seats that wait for approval.
 */

import type React from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useImportBatches, useWaitingSeatCount } from "../../../hooks/useImports";
import { failureAdvice } from "../../../lib/api";
import { countsText, type ImportStage, importStage, KIND_INFO } from "../../../lib/imports";
import { pluralize } from "../../../lib/utils";
import type { ImportBatch } from "../../../types";
import { Alert } from "../../common/Alert";
import { Button, buttonClasses } from "../../common/Button";
import { EmptyState } from "../../common/EmptyState";
import { ListRow } from "../../common/ListRow";
import { Skeleton } from "../../common/Skeleton";
import { ImportStatus } from "./ImportStatus";
import { Pager } from "./Pager";

/** How many imports the server puts on a page. */
const PAGE_SIZE = 25;

/**
 * The list of imports.
 *
 * @returns The page, a skeleton while it loads, or advice for when it cannot load.
 */
export const ImportListPage: React.FC = () => {
  const [page, setPage] = useState(1);
  const batches = useImportBatches(page);
  const waiting = useWaitingSeatCount().data ?? 0;

  return (
    <div data-density="compact" className="mx-auto w-full max-w-[960px] space-y-6 py-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-prose space-y-1">
          <h1 className="text-title text-text">Import data</h1>
          <p className="text-body text-muted">
            Bring clubs, people and past events from another system, with CSV or XLSX files.
          </p>
        </div>
        <Link to="/manage/import/new" className={buttonClasses()}>
          Upload a file
        </Link>
      </header>

      {waiting > 0 && (
        <Alert
          title={`${waiting} officer ${pluralize(waiting, "seat waits", "seats wait")} for approval`}
          action={
            <Link to="/manage/import/officers" className={buttonClasses("outline")}>
              Review
            </Link>
          }
        >
          A file never makes anyone an officer. Campus staff decide.
        </Alert>
      )}

      {batches.isPending && (
        <div role="status" aria-busy="true">
          <span className="sr-only">Loading imports</span>
          <Skeleton className="h-64 w-full" />
        </div>
      )}
      {batches.isError && (
        <Alert
          variant="danger"
          title={batches.data ? "This list may be out of date" : "The imports could not load"}
          action={
            <Button variant="outline" size="sm" onClick={() => batches.refetch()}>
              Try again
            </Button>
          }
        >
          {failureAdvice(batches.error)}
        </Alert>
      )}
      {batches.data?.count === 0 && (
        <EmptyState title="No imports yet" description="Start with clubs, then people." />
      )}
      {batches.data && batches.data.results.length > 0 && (
        <>
          <ul aria-label="Imports" className="border-t border-border">
            {batches.data.results.map((batch) => (
              <BatchRow key={batch.id} batch={batch} />
            ))}
          </ul>
          <Pager
            noun="Imports"
            page={page}
            pageSize={PAGE_SIZE}
            count={batches.data.count}
            onChange={setPage}
          />
        </>
      )}
    </div>
  );
};

/** Whether an import ended before all its rows were imported. */
const isStopped = (stage: ImportStage) =>
  stage === "apply_failed" || stage === "expired" || stage === "cancelled";

/**
 * One import: what it brings and from where, its file, where it stands and its counts.
 *
 * @param props - The import.
 * @returns A list item that opens the import.
 */
const BatchRow: React.FC<{ batch: ImportBatch }> = ({ batch }) => {
  const stage = importStage(batch);
  // The other counts of an import that was cancelled or stopped say what was planned.
  const written = isStopped(stage) ? (batch.counts.written ?? 0) : 0;
  const counts =
    stage === "applied" || stage === "review"
      ? countsText(batch.counts, stage === "applied")
      : written > 0 &&
        `${written.toLocaleString("en-US")} ${pluralize(written, "row was", "rows were")} imported`;

  return (
    <ListRow
      to={`/manage/import/${batch.id}`}
      title={`${KIND_INFO[batch.kind].label} from ${batch.source_label}`}
      meta={[
        batch.original_filename,
        new Date(batch.created_at).toLocaleString(undefined, {
          dateStyle: "medium",
          timeStyle: "short",
        }),
      ]}
      status={<ImportStatus stage={stage} />}
      footer={counts && <p className="text-small text-muted">{counts}</p>}
    />
  );
};
