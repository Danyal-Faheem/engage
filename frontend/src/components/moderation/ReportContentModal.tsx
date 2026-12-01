/**
 * Sheet where a member reports an update, event or club. It asks for a reason and optional details,
 * then confirms that staff will review it. Under 640px it is the shared bottom sheet.
 */

import type React from "react";
import { type FormEvent, useId, useState } from "react";
import { useFileContentReport } from "../../hooks/useContentReports";
import { requestErrorMessage } from "../../lib/api";
import { REPORT_REASONS, REPORT_SENT_MESSAGE, targetNoun } from "../../lib/contentReports";
import type { ContentReportReason, ContentReportTargetType } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Modal } from "../common/Modal";

/** Longest details text the API accepts. */
const DETAILS_MAX_LENGTH = 1000;

/** Props for {@link ReportContentModal}. */
export interface ReportContentModalProps {
  /** Whether the sheet is open. */
  isOpen: boolean;
  /** Closes the sheet. */
  onClose: () => void;
  /** What is being reported. */
  targetType: ContentReportTargetType;
  /** Primary key of the item being reported. */
  targetId: string;
  /** Name of the item, shown under the heading so the member knows what they report. */
  targetTitle: string;
}

/**
 * Report sheet for one update, event or club.
 *
 * @param props - The item, and whether the sheet is open.
 * @returns The report form, or the confirmation once it is filed.
 */
export const ReportContentModal: React.FC<ReportContentModalProps> = ({
  isOpen,
  onClose,
  targetType,
  targetId,
  targetTitle,
}) => {
  const file = useFileContentReport();
  const groupId = useId();
  const detailsId = useId();
  const [reason, setReason] = useState<ContentReportReason | null>(null);
  const [details, setDetails] = useState("");
  const [reasonError, setReasonError] = useState<string | null>(null);
  const noun = targetNoun(targetType);
  const isSent = file.isSuccess;

  // Clears the sheet, so the next report starts from an empty form.
  const close = () => {
    file.reset();
    setReason(null);
    setDetails("");
    setReasonError(null);
    onClose();
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!reason) {
      setReasonError("Choose a reason for the report.");
      return;
    }
    file.mutate({
      target_type: targetType,
      target_id: targetId,
      reason,
      details: details.trim(),
    });
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      title={`Report this ${noun}`}
      subtitle={targetTitle}
      maxWidth="sm"
    >
      {isSent ? (
        <div className="space-y-4">
          <Alert variant="success">{REPORT_SENT_MESSAGE}</Alert>
          <div className="flex justify-end border-t border-border pt-4">
            <Button variant="primary" onClick={close}>
              Done
            </Button>
          </div>
        </div>
      ) : (
        <form className="space-y-4" onSubmit={submit} noValidate>
          <fieldset
            className="space-y-2"
            aria-describedby={reasonError ? `${groupId}-error` : undefined}
          >
            <legend className="text-body font-semibold text-text">
              Why are you reporting this?
            </legend>
            {REPORT_REASONS.map((option) => (
              <label
                key={option.value}
                className="flex min-h-11 cursor-pointer items-center gap-3 rounded-control border border-border px-3"
              >
                <input
                  type="radio"
                  name={groupId}
                  value={option.value}
                  checked={reason === option.value}
                  onChange={() => {
                    setReason(option.value);
                    setReasonError(null);
                  }}
                  className="size-4"
                />
                <span className="text-body text-text">{option.label}</span>
              </label>
            ))}
            {reasonError && (
              <p id={`${groupId}-error`} className="text-small text-danger-text">
                {reasonError}
              </p>
            )}
          </fieldset>

          <FormField
            id={detailsId}
            label="Details (optional)"
            hint={`Say what is wrong, so staff can check it. Up to ${DETAILS_MAX_LENGTH} characters.`}
          >
            {(a11y) => (
              <textarea
                {...a11y}
                rows={3}
                maxLength={DETAILS_MAX_LENGTH}
                value={details}
                onChange={(event) => setDetails(event.target.value)}
                className={controlClassName}
              />
            )}
          </FormField>

          {file.isError && (
            <Alert variant="danger">
              {requestErrorMessage(file.error, "The report was not sent. Try again.")}
            </Alert>
          )}

          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={close}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" isLoading={file.isPending}>
              Send report
            </Button>
          </div>
        </form>
      )}
    </Modal>
  );
};
