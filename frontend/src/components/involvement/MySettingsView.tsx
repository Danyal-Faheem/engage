/**
 * Privacy & account settings view (/me/settings and /c/:contextId/me/settings).
 *
 * Lets the signed-in user download a JSON copy of their personal data or permanently
 * erase their account details into an anonymized tombstone.
 */

import { useQueryClient } from "@tanstack/react-query";
import { Download, Trash2 } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { ApiError, api, fetchPersonalDataExport } from "../../lib/api";
import { saveBlob } from "../../lib/download";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { FormField } from "../common/FormField";
import { Input } from "../common/Input";
import { Breadcrumbs } from "../shell/Breadcrumbs";
import { NotificationPreferences } from "./NotificationPreferences";

/**
 * Self-service privacy and account management page.
 *
 * @returns Settings view with personal data export and typed-confirmation account deletion.
 */
export const MySettingsView: React.FC = () => {
  const contextId = useCourseContext();
  const base = contextId ? `/c/${contextId}` : "";
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const [isExporting, setIsExporting] = useState(false);
  const [exportSuccess, setExportSuccess] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  const [confirmation, setConfirmation] = useState("");
  const [confirmError, setConfirmError] = useState<string | undefined>(undefined);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);

  const handleDownloadExport = async () => {
    setExportError(null);
    setExportSuccess(false);
    setIsExporting(true);
    try {
      const { blob, filename } = await fetchPersonalDataExport();
      saveBlob(blob, filename);
      setExportSuccess(true);
    } catch (err) {
      setExportError(
        err instanceof ApiError ? err.message : "Could not download your data. Try again.",
      );
    } finally {
      setIsExporting(false);
    }
  };

  const handleDeleteAccount = async (event: React.FormEvent) => {
    event.preventDefault();
    setDeleteError(null);
    if (confirmation !== "DELETE") {
      setConfirmError("Type DELETE in capital letters to confirm.");
      return;
    }
    setConfirmError(undefined);
    setIsDeleting(true);
    try {
      await api.account.deleteAccount(confirmation);
      queryClient.clear();
      navigate("/login", { replace: true });
    } catch (err) {
      setDeleteError(
        err instanceof ApiError ? err.message : "Could not delete your account. Try again.",
      );
      setIsDeleting(false);
    }
  };

  return (
    <div className="mx-auto max-w-2xl space-y-8">
      <Breadcrumbs
        items={[{ label: "My activity", to: `${base}/me` }, { label: "Privacy & account" }]}
      />

      <div>
        <h1 className="text-title text-text">Privacy &amp; account</h1>
        <p className="mt-1 text-body text-muted">
          Download a copy of the data Engage holds for you, or permanently remove your personal
          details.
        </p>
      </div>

      <NotificationPreferences />

      <section
        aria-labelledby="export-data-heading"
        className="space-y-4 rounded-card border border-border bg-surface p-5 sm:p-6"
      >
        <div className="space-y-1">
          <h2 id="export-data-heading" className="text-heading text-text">
            Download my data
          </h2>
          <p className="text-body text-muted">
            Save a JSON file containing your profile, club memberships, event RSVPs, attendance
            records, mirrored course data, calendar feed metadata, notifications and reminder
            settings, club images you uploaded, and audit activity. Secrets and password hashes are
            never included.
          </p>
        </div>

        {exportSuccess && (
          <Alert variant="success" title="Export downloaded">
            Your personal data file has been saved to your device.
          </Alert>
        )}
        {exportError && (
          <Alert variant="danger" title="Export failed">
            {exportError}
          </Alert>
        )}

        <Button
          type="button"
          variant="secondary"
          size="lg"
          isLoading={isExporting}
          onClick={() => void handleDownloadExport()}
        >
          <Download className="size-4" aria-hidden="true" />
          <span>Download my data</span>
        </Button>
      </section>

      <section
        aria-labelledby="delete-account-heading"
        className="space-y-4 rounded-card border border-border bg-surface p-5 sm:p-6"
      >
        <div className="space-y-2">
          <h2 id="delete-account-heading" className="text-heading text-text">
            Delete my account
          </h2>
          <p className="text-body text-muted">
            Deleting your account permanently removes your personal details and signs you out.
          </p>
        </div>

        <div className="space-y-3 text-small text-text">
          <div>
            <h3 className="font-semibold text-text">What is deleted</h3>
            <ul className="mt-1 list-disc space-y-1 pl-5 text-muted">
              <li>Your name, email address, and active browser sessions.</li>
              <li>Your LMS and SSO sign-in links (signing in later creates a new account).</li>
              <li>Your calendar feed links, pending launches, and queued emails.</li>
            </ul>
          </div>
          <div>
            <h3 className="font-semibold text-text">What stays anonymized</h3>
            <ul className="mt-1 list-disc space-y-1 pl-5 text-muted">
              <li>
                Club memberships, event RSVPs, attendance history, and audit entries remain for
                campus record integrity, shown only as “Former member”.
              </li>
            </ul>
          </div>
        </div>

        <form onSubmit={(e) => void handleDeleteAccount(e)} className="space-y-4 pt-1">
          <FormField
            id="delete-confirmation"
            label="Type DELETE to confirm"
            hint="Enter DELETE in capital letters to enable permanent account deletion."
            error={confirmError}
          >
            {(a11y) => (
              <Input
                {...a11y}
                type="text"
                autoComplete="off"
                placeholder="DELETE"
                value={confirmation}
                onChange={(e) => {
                  setConfirmation(e.target.value);
                  if (confirmError) setConfirmError(undefined);
                }}
              />
            )}
          </FormField>

          {deleteError && (
            <Alert variant="danger" title="Account deletion failed">
              {deleteError}
            </Alert>
          )}

          <Button
            type="submit"
            variant="danger"
            size="lg"
            disabled={confirmation !== "DELETE" || isDeleting}
            isLoading={isDeleting}
          >
            <Trash2 className="size-4" aria-hidden="true" />
            <span>Delete my account</span>
          </Button>
        </form>
      </section>
    </div>
  );
};
