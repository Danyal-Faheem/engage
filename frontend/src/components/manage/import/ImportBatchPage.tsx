/**
 * Staff page at /manage/import/:batchId. It follows one import through its steps and says at each
 * what can be done next. The page reads the state from the server, so it can be left and opened
 * again at any time.
 */

import type React from "react";
import { Fragment, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  type ImportStep,
  importKey,
  useImportBatch,
  useImportChoices,
  useImportStep,
} from "../../../hooks/useImports";
import { ApiError, failureAdvice, fetchImportCsv } from "../../../lib/api";
import {
  applyConsequences,
  cancelledHalfway,
  countsText,
  existingPeopleText,
  hasRowsToApply,
  type ImportStage,
  importStage,
  isImportRunning,
  KIND_INFO,
  resultTone,
  skippedText,
  writtenText,
} from "../../../lib/imports";
import { pluralize } from "../../../lib/utils";
import type { ImportBatch } from "../../../types";
import { Alert } from "../../common/Alert";
import { Button, buttonClasses } from "../../common/Button";
import { Modal } from "../../common/Modal";
import { Skeleton } from "../../common/Skeleton";
import { CsvDownloadButton } from "../../reports/ReportParts";
import { Breadcrumbs } from "../../shell/Breadcrumbs";
import { ColumnMappingForm } from "./ColumnMappingForm";
import { ImportRowList } from "./ImportRowList";
import { ImportStatus } from "./ImportStatus";
import { OfficerApprovalList } from "./OfficerApprovalList";

/** Link to the upload page, for an import that ends here. */
const UploadLink: React.FC<{ label: string; variant?: "primary" | "outline" }> = ({
  label,
  variant = "primary",
}) => (
  <Link to="/manage/import/new" className={buttonClasses(variant)}>
    {label}
  </Link>
);

/**
 * The page of one import.
 *
 * @param props - The import in the address.
 * @returns The page, a skeleton while it loads, or advice for when it cannot load.
 */
export const ImportBatchPage: React.FC<{ batchId: string }> = ({ batchId }) => {
  const query = useImportBatch(batchId);
  const batch = query.data;
  const isMissing = query.error instanceof ApiError && query.error.status === 404;

  return (
    <div data-density="compact" className="mx-auto w-full max-w-[960px] py-6">
      <Breadcrumbs
        items={[
          { label: "Import data", to: "/manage/import" },
          { label: batch ? KIND_INFO[batch.kind].label : "Import" },
        ]}
      />
      <div className="space-y-6">
        {query.isPending && (
          <div role="status" aria-busy="true">
            <span className="sr-only">Loading the import</span>
            <Skeleton className="h-64 w-full" />
          </div>
        )}
        {query.isError && (
          <Alert
            variant="danger"
            title={
              isMissing
                ? "This import does not exist"
                : batch
                  ? "This page could not update"
                  : "The import could not load"
            }
            action={
              !isMissing && (
                <Button variant="outline" size="sm" onClick={() => query.refetch()}>
                  Try again
                </Button>
              )
            }
          >
            {isMissing ? "Choose one from the list of imports." : failureAdvice(query.error)}
            {batch && isImportRunning(batch) && " Engage asks again every 15 seconds."}
          </Alert>
        )}
        {batch && <Batch batch={batch} isUpToDate={!query.isError} />}
      </div>
    </div>
  );
};

/** Why the server did not take a step. */
interface Refusal {
  reason: string;
  action: ImportStep["action"];
  /** Where the import stood after that. */
  stage: ImportStage;
}

/** Whether the server has these columns. It leaves out the ones without a field. */
function hasColumns(batch: ImportBatch, mapping: Readonly<Record<string, string>> | null): boolean {
  return (
    mapping !== null &&
    batch.headers.every((column) => (batch.mapping[column] ?? "") === (mapping[column] ?? ""))
  );
}

/** What a colleague did while the page was open: chose the columns, or had the rows checked. */
type ForeignChange = "columns" | "check";

/** Props for {@link Batch}. */
interface BatchProps {
  batch: ImportBatch;
  /** Whether the last request worked. If not, the page says so instead of that it updates. */
  isUpToDate: boolean;
}

/**
 * What an import is and where it stands, then the part of the page for that stage.
 *
 * @param props - The import.
 * @returns The page below the breadcrumbs.
 */
const Batch: React.FC<BatchProps> = ({ batch, isUpToDate }) => {
  const step = useImportStep(batch.id);
  // The step that waits for a confirmation. It keeps which check the numbers in it come from.
  const [dialog, setDialog] = useState<ImportStep | null>(null);
  const [isChangingColumns, setIsChangingColumns] = useState(false);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [change, setChange] = useState<ForeignChange | null>(null);
  const stage = importStage(batch);
  const validatedAt = batch.validated_at;
  const isEditingReview = isChangingColumns && stage === "review";
  const isMapping = stage === "mapping" || stage === "check_failed" || isEditingReview;
  const statusRef = useRef<HTMLDivElement>(null);
  const shown = useRef({ stage, validatedAt, isMapping });
  // Whether the next change comes from a step that was started here, and not from a colleague.
  const isOwnStep = useRef(false);
  // The columns that were sent last. They can be saved although no answer came back.
  const sentColumns = useRef<Record<string, string> | null>(null);

  useEffect(() => {
    const before = shown.current;
    shown.current = { stage, validatedAt, isMapping };
    if (before.stage === stage && before.validatedAt === validatedAt) {
      if (before.isMapping !== isMapping) {
        document.getElementById(isMapping ? "import-columns" : "import-review")?.focus();
      }
      return;
    }
    setIsChangingColumns(false);
    setDialog(null);
    // What the page said during a check still explains the numbers after it.
    if (before.stage !== "checking" || stage !== "review") {
      const hasNewCheck = before.stage === "review" && (stage === "review" || stage === "checking");
      const isOwnMapping = before.isMapping && hasColumns(batch, sentColumns.current);
      if (isOwnStep.current || isOwnMapping) setChange(null);
      else setChange(before.isMapping ? "columns" : hasNewCheck ? "check" : null);
      // A refusal is over when the import goes on, unless it came together with this stage.
      setRefusal((last) => (last?.stage === stage ? last : null));
    }
    isOwnStep.current = false;
    sentColumns.current = null;
    // The button or form that had the focus is gone with the old stage. Somebody who reads
    // another part of the page is left alone.
    const focused = document.activeElement;
    if (!focused || focused === document.body || focused.closest("[role=dialog]")) {
      statusRef.current?.focus();
    }
  }, [batch, stage, validatedAt, isMapping]);

  const run = (next: ImportStep) => {
    isOwnStep.current = true;
    if (next.action === "mapping") sentColumns.current = next.mapping;
    setRefusal(null);
    step.mutate(next, {
      onError: (error, _next, _result, { client }) => {
        // The import was loaded again, but the page may not show it yet.
        const latest = client.getQueryData<ImportBatch>(importKey(batch.id)) ?? batch;
        const now = importStage(latest);
        isOwnStep.current =
          now !== shown.current.stage || latest.validated_at !== shown.current.validatedAt;
        // The step can be done when only its answer was lost. The new stage then says enough.
        const isRefused = error instanceof ApiError && error.status < 500;
        if (!isRefused && now !== stage) return;
        // The server names only a new check, but a colleague can also have cancelled the import.
        const isTaken =
          next.action === "apply" &&
          error instanceof ApiError &&
          error.fields?.validated_at !== undefined &&
          now !== "review" &&
          now !== "checking";
        setRefusal({
          reason: isTaken
            ? "Somebody else was faster. This is where the import stands now."
            : failureAdvice(error),
          action: next.action,
          stage: now,
        });
      },
      onSettled: () => setDialog(null),
    });
  };
  // The form shows its own refusals, as long as it is there.
  const isAboutForm = isMapping && refusal?.action === "mapping";

  const cancelButton = (
    <Button type="button" variant="outline" onClick={() => setDialog({ action: "cancel" })}>
      Cancel import
    </Button>
  );

  return (
    <>
      <header className="space-y-1">
        <h1 className="break-words text-title text-text">
          {KIND_INFO[batch.kind].label} from {batch.source_label}
        </h1>
        <p className="break-words text-body text-muted">
          {batch.original_filename}, uploaded{" "}
          {new Date(batch.created_at).toLocaleString(undefined, {
            dateStyle: "medium",
            timeStyle: "short",
          })}
          {batch.created_by_name && ` by ${batch.created_by_name}`}
        </p>
        {batch.sign_in_name && (
          <p className="break-words text-body text-muted">Sign-in: {batch.sign_in_name}</p>
        )}
        <div ref={statusRef} tabIndex={-1} role="status" className="w-fit rounded-control pt-1">
          <span className="sr-only">Status: </span>
          <ImportStatus batch={batch} className="text-body font-semibold" />
        </div>
        {(isMapping || stage === "review") && (
          <p className="text-small text-muted">
            Engage keeps the file for at most 7 days after the upload. Finish this import before
            that.
          </p>
        )}
      </header>

      {refusal && !isAboutForm && (
        <Alert variant="danger" title="That did not work">
          {refusal.reason}
        </Alert>
      )}
      {change && (
        <Alert role="status" variant="warning" title="This import changed in the meantime">
          {change === "columns"
            ? "The columns you chose here were not saved."
            : "The rows were checked again. Review the new numbers before you apply them."}
        </Alert>
      )}

      {isMapping ? (
        <MappingStep
          batch={batch}
          isSaving={step.isPending && step.variables.action === "mapping"}
          refusal={isAboutForm ? refusal.reason : null}
          onSubmit={(mapping) => run({ action: "mapping", mapping })}
          secondaryAction={
            isEditingReview ? (
              <Button type="button" variant="outline" onClick={() => setIsChangingColumns(false)}>
                Back to the review
              </Button>
            ) : (
              cancelButton
            )
          }
        />
      ) : (
        <StageBody
          batch={batch}
          isUpToDate={isUpToDate}
          isBusy={step.isPending}
          // A refusal here means that the file is gone, so trying again cannot help.
          canReread={!(step.error instanceof ApiError && step.error.status === 400)}
          onReread={() => run({ action: "reread" })}
          onApply={() => setDialog({ action: "apply", validatedAt })}
          onContinue={() => run({ action: "apply", validatedAt })}
          onChangeColumns={() => {
            setRefusal(null);
            setIsChangingColumns(true);
          }}
          cancelButton={cancelButton}
        />
      )}

      <Modal
        isOpen={dialog?.action === "apply"}
        onClose={() => setDialog(null)}
        title={`Import ${KIND_INFO[batch.kind].label.toLowerCase()}?`}
      >
        <div className="space-y-5">
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-body">
            {[
              ["System", batch.source_label],
              ["File", batch.original_filename],
              ...(batch.sign_in_name ? [["Sign-in", batch.sign_in_name]] : []),
            ].map(([term, value]) => (
              <Fragment key={term}>
                <dt className="text-muted">{term}</dt>
                <dd className="break-words font-semibold text-text">{value}</dd>
              </Fragment>
            ))}
          </dl>
          <div className="space-y-2 text-body text-text">
            {applyConsequences(batch).map((line) => (
              <p key={line}>{line}</p>
            ))}
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => setDialog(null)}>
              Back
            </Button>
            <Button isLoading={step.isPending} onClick={() => dialog && run(dialog)}>
              Apply import
            </Button>
          </div>
        </div>
      </Modal>
      <Modal
        isOpen={dialog?.action === "cancel"}
        onClose={() => setDialog(null)}
        title="Cancel this import?"
      >
        <div className="space-y-5">
          <p className="text-body text-text">
            {stage === "apply_failed" || (batch.counts.written ?? 0) > 0
              ? `${writtenText(batch.counts)} Cancelling does not undo anything. The other rows are not imported, and the uploaded file is deleted.`
              : "Nothing was imported, and the uploaded file is deleted. To import it later, upload it again."}
          </p>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => setDialog(null)}>
              Keep it
            </Button>
            <Button
              variant="danger"
              isLoading={step.isPending}
              onClick={() => dialog && run(dialog)}
            >
              Cancel import
            </Button>
          </div>
        </div>
      </Modal>
    </>
  );
};

/** Props for {@link MappingStep}. */
interface MappingStepProps {
  batch: ImportBatch;
  isSaving: boolean;
  /** Why the server refused the columns, if it did. */
  refusal: string | null;
  onSubmit: (mapping: Record<string, string>) => void;
  /** The button beside "Check the rows". */
  secondaryAction: React.ReactNode;
}

/**
 * Choosing the columns, before the first check and after one that failed.
 *
 * @param props - The import, the last refusal and the actions.
 * @returns The form, once the fields are known.
 */
const MappingStep: React.FC<MappingStepProps> = ({
  batch,
  isSaving,
  refusal,
  onSubmit,
  secondaryAction,
}) => {
  const choices = useImportChoices();
  const columns = choices.data?.kinds.find((option) => option.kind === batch.kind)?.columns;
  return (
    <>
      {batch.status === "failed" && (
        <Alert variant="danger" title="The rows were not checked">
          <p>{batch.error_message}</p>
          <p>
            {writtenText(batch.counts)} Your columns are kept. You can check the rows again until
            Engage deletes the file.
          </p>
        </Alert>
      )}
      <section aria-labelledby="import-columns" className="space-y-4">
        <div className="max-w-prose space-y-1">
          <h2 id="import-columns" tabIndex={-1} className="w-fit text-heading text-text">
            Choose the columns
          </h2>
          <p className="text-body text-muted">
            Engage filled in the columns it knows. Checking the rows does not import anything.
          </p>
        </div>
        {choices.isPending && (
          <div role="status" aria-busy="true">
            <span className="sr-only">Loading the fields</span>
            <Skeleton className="h-64 w-full" />
          </div>
        )}
        {choices.isError && !choices.data && (
          <Alert
            variant="danger"
            title="The fields could not load"
            action={
              <Button variant="outline" size="sm" onClick={() => choices.refetch()}>
                Try again
              </Button>
            }
          >
            {failureAdvice(choices.error)}
          </Alert>
        )}
        {columns && (
          <ColumnMappingForm
            batch={batch}
            columns={columns}
            isSaving={isSaving}
            refusal={refusal}
            onSubmit={onSubmit}
            secondaryAction={secondaryAction}
          />
        )}
      </section>
    </>
  );
};

/** Props for {@link StageBody}. */
interface StageBodyProps extends BatchProps {
  isBusy: boolean;
  canReread: boolean;
  onReread: () => void;
  /** Asks for a confirmation first. */
  onApply: () => void;
  /** Goes on with an import that stopped. It was confirmed before. */
  onContinue: () => void;
  onChangeColumns: () => void;
  cancelButton: React.ReactNode;
}

/**
 * The part of the page for a stage: what happened, and the ways on.
 *
 * @param props - The import and the actions.
 * @returns The notice, the actions and, where it still has them, the rows.
 */
const StageBody: React.FC<StageBodyProps> = ({
  batch,
  isUpToDate,
  isBusy,
  canReread,
  onReread,
  onApply,
  onContinue,
  onChangeColumns,
  cancelButton,
}) => {
  const errors = batch.counts.error ?? 0;
  const written = batch.counts.written ?? 0;
  const hasWritten = written > 0;
  const hasRows = batch.headers.length > 0;
  const rowsDeleted = (
    <p className="text-body text-muted">
      The rows of this import were deleted after the retention time. Imported records stay.
    </p>
  );
  const remarks = batch.counts.remarks ?? 0;
  const skipped = skippedText(batch.counts);
  const hasRemarks = remarks > 0 || skipped !== null;
  const problems = [errors > 0 && "errors", hasRemarks && "remarks"].filter(Boolean);
  const downloadProblems = hasRows && problems.length > 0 && (
    <CsvDownloadButton
      label={`Download ${problems.join(" and ")}`}
      onDownload={() => fetchImportCsv(`${batch.id}/errors.csv`)}
    />
  );

  switch (importStage(batch)) {
    case "reading":
      return (
        <RunningNotice isUpToDate={isUpToDate} cancelButton={cancelButton}>
          Next, you choose the columns.
        </RunningNotice>
      );
    case "checking":
      return (
        <RunningNotice isUpToDate={isUpToDate} cancelButton={cancelButton}>
          Nothing is imported yet. Next, you review every row.
        </RunningNotice>
      );
    case "applying":
      return (
        <>
          {hasWritten && (
            <p className="text-body text-text">
              {written.toLocaleString("en-US")} {pluralize(written, "row")} written so far.
            </p>
          )}
          <RunningNotice isUpToDate={isUpToDate}>It cannot be cancelled now.</RunningNotice>
        </>
      );

    case "review": {
      const canApply = hasRowsToApply(batch.counts);
      const known = existingPeopleText(batch);
      return (
        <>
          <section aria-labelledby="import-review" className="space-y-4">
            <div className="max-w-prose space-y-1">
              <h2 id="import-review" tabIndex={-1} className="w-fit text-heading text-text">
                Review the rows
              </h2>
              <p className="text-body text-text">
                {countsText(batch.counts, false) || "The file has no rows"}.{" "}
                {hasWritten ? writtenText(batch.counts) : "Nothing is imported yet."}
              </p>
              {remarks > 0 && (
                <p className="text-body text-text">
                  {remarks.toLocaleString("en-US")} {pluralize(remarks, "row has", "rows have")} a
                  remark to read.
                </p>
              )}
              {known && <p className="text-body text-text">{known}</p>}
              {skipped && <p className="text-body text-text">{skipped}</p>}
              {errors > 0 && (
                <p className="text-body text-text">
                  {canApply
                    ? `${pluralize(errors, "The row with an error is", "Rows with an error are")} left out. Correct ${pluralize(errors, "it", "them")} in your file and upload it again, now or later.`
                    : "Every row has an error, so there is nothing to import. Correct your file and upload it again."}
                </p>
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              {canApply ? (
                <Button onClick={onApply}>Apply import</Button>
              ) : (
                <UploadLink label="Upload a corrected file" />
              )}
              {downloadProblems}
              {!hasWritten && (
                <Button variant="outline" onClick={onChangeColumns}>
                  Change the columns
                </Button>
              )}
              {cancelButton}
            </div>
          </section>
          {/* A new check has other rows, so the list starts again. */}
          <ImportRowList key={batch.validated_at} batch={batch} />
        </>
      );
    }

    case "applied": {
      const tone = resultTone(batch.counts);
      const result = countsText(batch.counts, true) || "Nothing to import";
      return (
        <>
          <Alert
            variant={tone === "success" && !hasWritten ? "info" : tone}
            title={tone === "danger" ? `Nothing was imported: ${result}` : result}
          >
            {skipped && <p>{skipped}</p>}
            {errors > 0
              ? `Correct the ${pluralize(errors, "row")} with an error in your file and upload it again.`
              : batch.kind === "people"
                ? "Next, import the memberships. These people appear in clubs after that."
                : "Go on with the next file, or check the result in the clubs."}
            {tone === "warning" && " The rows that were imported then change nothing."}
          </Alert>
          <div className="flex flex-wrap gap-2">
            <UploadLink label="Upload the next file" variant="outline" />
            {downloadProblems}
          </div>
          {batch.kind === "memberships" && <OfficerApprovalList headingLevel={2} />}
          {hasRows ? <ImportRowList batch={batch} /> : rowsDeleted}
        </>
      );
    }

    case "read_failed":
      return (
        <>
          <Alert variant="danger" title="The file was not read">
            <p>{batch.error_message}</p>
            <p>Nothing was imported.</p>
          </Alert>
          <div className="flex flex-wrap gap-2">
            <UploadLink label="Upload a corrected file" />
            {canReread && (
              <Button variant="outline" isLoading={isBusy} onClick={onReread}>
                Try again
              </Button>
            )}
            {cancelButton}
          </div>
        </>
      );

    case "apply_failed":
      return (
        <>
          <Alert variant="danger" title="The import stopped">
            <p>{batch.error_message}</p>
            <p>{writtenText(batch.counts)} The list below says which rows are not imported yet.</p>
          </Alert>
          <div className="flex flex-wrap gap-2">
            <Button isLoading={isBusy} onClick={onContinue}>
              Import the rest
            </Button>
            {cancelButton}
          </div>
          <ImportRowList batch={batch} isPartial />
        </>
      );

    case "expired":
      return (
        <>
          <Alert variant="warning" title="The import stopped, and it cannot go on">
            {writtenText(batch.counts)} The data of the other rows was deleted after the retention
            time. Upload the file again to import them.
          </Alert>
          <UploadLink label="Upload the file again" />
        </>
      );

    default: {
      const isHalfway = cancelledHalfway(batch);
      return (
        <>
          <Alert
            variant={isHalfway ? "warning" : "info"}
            title={
              isHalfway
                ? "This import was cancelled after it had started"
                : "Nothing was imported from this file"
            }
          >
            {isHalfway
              ? `${writtenText(batch.counts)} The other rows were not imported.`
              : `${batch.error_message || "It was cancelled."} The uploaded file was deleted.`}
          </Alert>
          <UploadLink label="Upload a file" />
          {isHalfway && (hasRows ? <ImportRowList batch={batch} isPartial /> : rowsDeleted)}
        </>
      );
    }
  }
};

/** Props for {@link RunningNotice}. */
interface RunningNoticeProps {
  isUpToDate: boolean;
  /** What comes next. */
  children: React.ReactNode;
  cancelButton?: React.ReactNode;
}

/**
 * Says that the background worker is busy with the import, and what to do when it is not.
 *
 * @param props - What comes next, and the button that cancels when it is possible.
 * @returns The notice.
 */
const RunningNotice: React.FC<RunningNoticeProps> = ({ isUpToDate, children, cancelButton }) => (
  <>
    {isUpToDate && (
      <Alert title="This page updates by itself">
        <p>You can leave it and come back later. {children}</p>
        <p>
          If nothing changes for several minutes, check on{" "}
          <Link to="/manage/setup" className="font-semibold underline">
            Setup health
          </Link>{" "}
          that the background worker runs.
        </p>
      </Alert>
    )}
    {cancelButton}
  </>
);
