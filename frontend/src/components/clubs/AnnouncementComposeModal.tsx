/**
 * Compose sheet for club and course space updates. Officers and campus staff post a title, a
 * plain-text body and an audience, and see a preview first. Editing an update changes its title
 * and body only, because the audience is fixed at posting.
 */

import type React from "react";
import { useState } from "react";
import { useCreateAnnouncement, useUpdateAnnouncement } from "../../hooks/useAnnouncements";
import { requestErrorMessage } from "../../lib/api";
import type { Announcement, AnnouncementAudience, Organization } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Input } from "../common/Input";
import { LinkedText } from "../common/LinkedText";
import { Modal } from "../common/Modal";

/** Longest title the API accepts. */
const TITLE_MAX_LENGTH = 200;
/** Longest body the API accepts. */
const BODY_MAX_LENGTH = 5000;

/** Props for {@link AnnouncementComposeModal}. */
export interface AnnouncementComposeModalProps {
  /** The club or course space the update is for. */
  organization: Organization;
  /** The update being edited, or null to post a new one. */
  announcement: Announcement | null;
  /** Closes the sheet, after a save or from Cancel. */
  onClose: () => void;
}

/**
 * Builds the audience choices. The wording follows whether the space is a club or a course.
 *
 * @param noun - "club" or "space", used in the everyone option.
 * @returns The two audience options with plain-language labels and hints.
 */
function audienceOptions(
  noun: string,
): { value: AnnouncementAudience; label: string; hint: string }[] {
  return [
    {
      value: "all_members",
      label: `Everyone in this ${noun}`,
      hint: "Members and officers see it. It is also sent to their inbox and email.",
    },
    {
      value: "officers",
      label: "Officers only",
      hint: "Only officers and campus staff see it, and only they are notified.",
    },
  ];
}

/**
 * Officer compose sheet for posting or editing an update.
 *
 * @param props - The space, the update being edited (if any), and the close handler.
 * @returns The modal dialog.
 */
export const AnnouncementComposeModal: React.FC<AnnouncementComposeModalProps> = ({
  organization,
  announcement,
  onClose,
}) => {
  const isEdit = announcement !== null;
  const [title, setTitle] = useState(announcement?.title ?? "");
  const [body, setBody] = useState(announcement?.body ?? "");
  const [audience, setAudience] = useState<AnnouncementAudience>("all_members");
  const [saveError, setSaveError] = useState<string | null>(null);

  const createMutation = useCreateAnnouncement(organization.id);
  const updateMutation = useUpdateAnnouncement(organization.id);
  const isSaving = createMutation.isPending || updateMutation.isPending;
  const noun = organization.kind === "course_space" ? "space" : "club";
  const trimmedTitle = title.trim();
  const trimmedBody = body.trim();

  /**
   * Saves the update, then closes the sheet. A failed save keeps what the officer typed.
   *
   * @param event - The form submit event.
   */
  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    setSaveError(null);
    const handlers = {
      onSuccess: onClose,
      onError: (error: Error) =>
        setSaveError(requestErrorMessage(error, "The update was not saved. Try again.")),
    };
    if (announcement) {
      updateMutation.mutate(
        { id: announcement.id, title: trimmedTitle, body: trimmedBody },
        handlers,
      );
    } else {
      createMutation.mutate({ title: trimmedTitle, body: trimmedBody, audience }, handlers);
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={isEdit ? "Edit update" : "Post update"}
      subtitle={organization.name}
      maxWidth="lg"
    >
      <form onSubmit={handleSubmit} className="space-y-4">
        <FormField id="update-title" label="Title" hint={`Up to ${TITLE_MAX_LENGTH} characters.`}>
          {(a11y) => (
            <Input
              {...a11y}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              maxLength={TITLE_MAX_LENGTH}
              placeholder="For example, room change for Thursday"
              required
            />
          )}
        </FormField>

        <FormField
          id="update-body"
          label="Update"
          hint="Plain text. Web addresses that start with http:// or https:// become links."
        >
          {(a11y) => (
            <textarea
              {...a11y}
              value={body}
              onChange={(e) => setBody(e.target.value)}
              maxLength={BODY_MAX_LENGTH}
              rows={6}
              className={controlClassName}
              placeholder="What should members know?"
              required
            />
          )}
        </FormField>
        <p className="text-small text-muted">
          {body.length} of {BODY_MAX_LENGTH} characters
        </p>

        {!isEdit && (
          <fieldset className="space-y-2">
            <legend className="text-small font-medium text-text">Who should see this?</legend>
            {audienceOptions(noun).map((option) => (
              <label
                key={option.value}
                className="flex min-h-11 items-start gap-3 rounded-control border border-border p-3"
              >
                <input
                  type="radio"
                  name="update-audience"
                  value={option.value}
                  checked={audience === option.value}
                  onChange={() => setAudience(option.value)}
                  className="mt-1 size-4"
                />
                <span className="space-y-0.5">
                  <span className="block text-body text-text">{option.label}</span>
                  <span className="block text-small text-muted">{option.hint}</span>
                </span>
              </label>
            ))}
          </fieldset>
        )}

        <section aria-labelledby="update-preview-heading" className="space-y-2">
          <h3 id="update-preview-heading" className="text-small font-medium text-muted">
            Preview
          </h3>
          <div className="space-y-2 rounded-control border border-border bg-surface-subtle p-4">
            <p className="break-words text-subheading text-text">{trimmedTitle || "Your title"}</p>
            <p className="whitespace-pre-line break-words text-body text-text">
              {trimmedBody ? <LinkedText text={trimmedBody} /> : "Your update text appears here."}
            </p>
          </div>
        </section>

        {saveError && <Alert variant="danger">{saveError}</Alert>}

        <div className="flex flex-wrap justify-end gap-2 pt-2">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" isLoading={isSaving}>
            {isEdit ? "Save changes" : "Post update"}
          </Button>
        </div>
      </form>
    </Modal>
  );
};
