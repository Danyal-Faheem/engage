import React, { useState } from "react";
import { useUploadMedia } from "../../hooks/useMedia";
import { useUpdateOrganization } from "../../hooks/useOrganizations";
import { apiFormErrors } from "../../lib/api";
import { contactEmailError, requiredTextError, websiteError } from "../../lib/clubFormChecks";
import {
  type ClubLinkRow,
  chatLinkError,
  cleanLinkRows,
  linkRowsError,
  toLinkRows,
} from "../../lib/clubLinks";
import { type MediaKind, mediaUploadForm } from "../../lib/media";
import type { Organization, OrganizationUpdate } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Input } from "../common/Input";
import { Modal } from "../common/Modal";
import { ClubImageField, type ImageDraft } from "./ClubImageField";
import { ClubLinksField } from "./ClubLinksField";

export interface ClubEditModalProps {
  organization: Organization | null;
  isOpen: boolean;
  onClose: () => void;
}

/** Message for a cover saved without a description. Covers are read by screen readers. */
const COVER_ALT_REQUIRED = "Describe the cover image for people who use screen readers.";

/** Field-level messages for the club details, from this form or from the server. */
type DetailErrors = Partial<
  Record<
    | "tagline"
    | "description"
    | "contact_email"
    | "website_url"
    | "meeting_info"
    | "links"
    | "member_chat_url",
    string
  >
>;

/** The field names the server may return errors for, so they reach the right box. */
const DETAIL_FIELDS = [
  "tagline",
  "description",
  "contact_email",
  "website_url",
  "meeting_info",
  "links",
  "member_chat_url",
] as const;

/**
 * Officer tools modal for updating club profile tagline, description, contact email, external
 * website, meeting time, links, group chat link, logo and cover. Images are uploaded when the form
 * is saved, then attached.
 *
 * @param props - The club being edited, whether the modal is open, and its close handler.
 * @returns The edit dialog, or nothing when there is no club.
 */
export const ClubEditModal: React.FC<ClubEditModalProps> = ({ organization, isOpen, onClose }) => {
  const [tagline, setTagline] = useState(organization?.tagline ?? "");
  const [description, setDescription] = useState(organization?.description ?? "");
  const [contactEmail, setContactEmail] = useState(organization?.contact_email ?? "");
  const [websiteUrl, setWebsiteUrl] = useState(organization?.website_url ?? "");
  const [meetingInfo, setMeetingInfo] = useState(organization?.meeting_info ?? "");
  const [linkRows, setLinkRows] = useState<ClubLinkRow[]>(() => toLinkRows(organization?.links));
  const [chatUrl, setChatUrl] = useState(organization?.member_chat_url ?? "");
  const [detailErrors, setDetailErrors] = useState<DetailErrors>({});
  const [logoDraft, setLogoDraft] = useState<ImageDraft>({ kind: "keep" });
  const [coverDraft, setCoverDraft] = useState<ImageDraft>({ kind: "keep" });
  const [imageErrors, setImageErrors] = useState<Partial<Record<MediaKind, string>>>({});
  const [saveError, setSaveError] = useState<string | null>(null);

  // Sync state on opening
  React.useEffect(() => {
    if (organization) {
      setTagline(organization.tagline);
      setDescription(organization.description ?? "");
      setContactEmail(organization.contact_email ?? "");
      setWebsiteUrl(organization.website_url ?? "");
      setMeetingInfo(organization.meeting_info ?? "");
      setLinkRows(toLinkRows(organization.links));
      setChatUrl(organization.member_chat_url ?? "");
      setDetailErrors({});
      setLogoDraft({ kind: "keep" });
      setCoverDraft({ kind: "keep" });
      setImageErrors({});
      setSaveError(null);
    }
  }, [organization]);

  const updateMutation = useUpdateOrganization();
  const uploadMutation = useUploadMedia();
  const isSaving = updateMutation.isPending || uploadMutation.isPending;

  /**
   * Uploads the chosen images, then saves the profile with the resulting image ids. Nothing is
   * saved when an upload fails, so the officer can correct the file and try again.
   *
   * @param e - Form submit event.
   */
  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!organization) return;
    setSaveError(null);

    const errors: Partial<Record<MediaKind, string>> = {};
    if (coverDraft.kind === "upload" && coverDraft.altText.trim() === "") {
      errors.org_cover = COVER_ALT_REQUIRED;
    }
    if (Object.keys(errors).length > 0) {
      setImageErrors(errors);
      return;
    }
    setImageErrors({});

    // The form has no browser checks, so every field is checked here, in the app's own words.
    const problems: DetailErrors = {
      tagline: requiredTextError(tagline, "Add a short pitch for the club.") ?? undefined,
      description: requiredTextError(description, "Describe what the club does.") ?? undefined,
      contact_email: contactEmailError(contactEmail) ?? undefined,
      website_url: websiteError(websiteUrl) ?? undefined,
      links: linkRowsError(linkRows) ?? undefined,
      member_chat_url: chatLinkError(chatUrl) ?? undefined,
    };
    if (Object.values(problems).some((message) => message !== undefined)) {
      setDetailErrors(problems);
      return;
    }
    setDetailErrors({});

    const imageIds: Pick<OrganizationUpdate, "logo_id" | "cover_id"> = {};
    const drafts: [MediaKind, "logo_id" | "cover_id", ImageDraft][] = [
      ["org_logo", "logo_id", logoDraft],
      ["org_cover", "cover_id", coverDraft],
    ];
    for (const [kind, field, draft] of drafts) {
      if (draft.kind === "remove") {
        imageIds[field] = null;
      } else if (draft.kind === "upload") {
        try {
          const asset = await uploadMutation.mutateAsync(
            mediaUploadForm({
              organization: organization.id,
              kind,
              file: draft.file,
              altText: draft.altText,
            }),
          );
          imageIds[field] = asset.id;
        } catch (error) {
          const { fields, formError } = apiFormErrors(error, ["file", "alt_text", "kind"]);
          const message = fields.file ?? fields.alt_text ?? fields.kind ?? formError;
          setImageErrors({ [kind]: message ?? "That image could not be uploaded." });
          return;
        }
      }
    }

    updateMutation.mutate(
      {
        id: organization.id,
        data: {
          tagline,
          description,
          contact_email: contactEmail,
          website_url: websiteUrl,
          meeting_info: meetingInfo.trim(),
          links: cleanLinkRows(linkRows),
          // An empty string clears the chat link. null is refused by the API.
          member_chat_url: chatUrl.trim(),
          ...imageIds,
        },
      },
      {
        onSuccess: () => {
          onClose();
        },
        onError: (error) => {
          const { fields, formError } = apiFormErrors(error, DETAIL_FIELDS);
          const hasFieldError = Object.keys(fields).length > 0;
          setDetailErrors(fields);
          setSaveError(formError ?? (hasFieldError ? "Check the highlighted fields." : null));
        },
      },
    );
  };

  if (!organization) return null;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Edit club"
      subtitle={organization.name}
      maxWidth="lg"
    >
      {/* Browser checks are off, so every problem is reported with the message beside its box. */}
      <form onSubmit={handleSave} noValidate className="space-y-4">
        <FormField id="club-tagline" label="Tagline (Short Pitch)" error={detailErrors.tagline}>
          {(a11y) => (
            <Input
              {...a11y}
              value={tagline}
              onChange={(e) => setTagline(e.target.value)}
              placeholder="One-line overview of the club"
              required
            />
          )}
        </FormField>

        <FormField
          id="club-description"
          label="Detailed Description"
          error={detailErrors.description}
        >
          {(a11y) => (
            <textarea
              {...a11y}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={4}
              className={controlClassName}
              placeholder="Explain meetings, mission, projects, and activities..."
              required
            />
          )}
        </FormField>

        <ClubImageField
          imageKind="org_logo"
          label="Logo"
          hint="A square image works best. PNG, JPEG, WebP or GIF, up to 5 MB."
          savedUrl={organization.logo_url || null}
          savedAlt={organization.logo_alt_text ?? ""}
          altPlaceholder={organization.name}
          value={logoDraft}
          onChange={setLogoDraft}
          error={imageErrors.org_logo}
          disabled={isSaving}
        />

        <ClubImageField
          imageKind="org_cover"
          label="Cover"
          hint="A wide photo shown across the top of the club page. Up to 5 MB."
          savedUrl={organization.cover_image_url || null}
          savedAlt={organization.cover_alt_text ?? ""}
          altPlaceholder="Describe what the image shows"
          value={coverDraft}
          onChange={setCoverDraft}
          error={imageErrors.org_cover}
          disabled={isSaving}
        />

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField
            id="club-contact-email"
            label="Officer Contact Email"
            error={detailErrors.contact_email}
          >
            {(a11y) => (
              <Input
                {...a11y}
                type="email"
                value={contactEmail}
                onChange={(e) => setContactEmail(e.target.value)}
                placeholder="club@campus.edu"
                required
              />
            )}
          </FormField>
          <FormField
            id="club-website"
            label="Official Website URL"
            error={detailErrors.website_url}
          >
            {(a11y) => (
              <Input
                {...a11y}
                type="url"
                value={websiteUrl}
                onChange={(e) => setWebsiteUrl(e.target.value)}
                placeholder="https://..."
              />
            )}
          </FormField>
        </div>

        <FormField
          id="club-meeting-info"
          label="When you meet (optional)"
          hint="For example: Tuesdays, 6–8 pm, Engineering 204"
          error={detailErrors.meeting_info}
        >
          {(a11y) => (
            <Input
              {...a11y}
              value={meetingInfo}
              maxLength={160}
              onChange={(e) => setMeetingInfo(e.target.value)}
            />
          )}
        </FormField>

        <ClubLinksField
          id="club-links"
          rows={linkRows}
          onChange={(rows) => {
            setLinkRows(rows);
            setDetailErrors((previous) => ({ ...previous, links: undefined }));
          }}
          error={detailErrors.links}
        />

        <FormField
          id="club-chat-url"
          label="Group chat link (optional)"
          hint="Only members see this link. Use a link that starts with https://."
          error={detailErrors.member_chat_url}
        >
          {(a11y) => (
            <Input
              {...a11y}
              type="url"
              value={chatUrl}
              maxLength={500}
              onChange={(e) => setChatUrl(e.target.value)}
              placeholder="https://..."
            />
          )}
        </FormField>

        {saveError && <Alert variant="danger">{saveError}</Alert>}
        {!saveError && updateMutation.isError && (
          <Alert variant="danger">{updateMutation.error.message}</Alert>
        )}

        <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" isLoading={isSaving}>
            Save changes
          </Button>
        </div>
      </form>
    </Modal>
  );
};
