/**
 * One club image in the edit form: the saved image or a new file, with alt text and remove.
 */

import type React from "react";
import { useEffect, useId, useState } from "react";
import { ACCEPTED_IMAGE_TYPES, type MediaKind } from "../../lib/media";
import { safeAssetUrl } from "../../lib/url";
import { Button } from "../common/Button";
import { controlClassName } from "../common/FormField";

/**
 * What the form will do with a club image when it is saved.
 *
 * - `keep`: leave the saved image as it is.
 * - `remove`: detach the saved image.
 * - `upload`: upload this file and attach it.
 */
export type ImageDraft =
  | { kind: "keep" }
  | { kind: "remove" }
  | { kind: "upload"; file: File; altText: string };

export interface ClubImageFieldProps {
  /** Which image this is. Club covers need alt text before a new file can be saved. */
  imageKind: MediaKind;
  /** Noun for the image, e.g. "Logo", used in the heading and in the button and status text. */
  label: string;
  /**
   * Whether the group shows `label` as its heading. Turn it off where the section above already
   * names the image, so the heading is not repeated. Defaults to on.
   */
  showHeading?: boolean;
  /** Guidance under the heading. */
  hint: string;
  /** Saved image URL, or null when the club has none. */
  savedUrl: string | null;
  /** Saved alt text, used for the preview of the saved image. */
  savedAlt: string;
  /** Alt text placeholder for a new upload, usually the club name. */
  altPlaceholder: string;
  /**
   * Whether a new upload asks for its own alt text. Off for event covers, whose picture is
   * described by the event title. Defaults to on.
   */
  askAlt?: boolean;
  /** What happens to a new upload when the form is saved. Defaults to the club's save. */
  pendingNote?: string;
  /** Current draft, owned by the parent form. */
  value: ImageDraft;
  /** Called when the officer picks, edits, removes or restores the image. */
  onChange: (next: ImageDraft) => void;
  /** Field-level error from validation or the server. */
  error?: string;
  /** Disables every control while the form is saving. */
  disabled?: boolean;
}

/**
 * Accept attribute for the file input: the raster formats the server decodes, never SVG.
 */
const ACCEPT = ACCEPTED_IMAGE_TYPES.join(",");

/**
 * Form field for a club logo or cover. It previews the saved or chosen image, shows the status
 * in words, and offers choose, remove and restore. Alt text is asked for with a new file only,
 * because the saved description cannot be edited without uploading again.
 *
 * @param props - Saved state, the draft and the callbacks that change it.
 * @returns A labelled group with the preview, file input, alt text and actions.
 */
export const ClubImageField: React.FC<ClubImageFieldProps> = ({
  imageKind,
  label,
  showHeading = true,
  hint,
  savedUrl,
  savedAlt,
  altPlaceholder,
  askAlt = true,
  pendingNote = "It is not saved until you save the club.",
  value,
  onChange,
  error,
  disabled = false,
}) => {
  const id = useId();
  const pendingFile = value.kind === "upload" ? value.file : null;
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);

  // A chosen file is shown from an object URL, released when the file changes or the form closes.
  useEffect(() => {
    if (!pendingFile) {
      setPreviewUrl(null);
      return undefined;
    }
    const url = URL.createObjectURL(pendingFile);
    setPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [pendingFile]);

  const savedSrc = safeAssetUrl(savedUrl);
  const keepsSaved = value.kind === "keep";
  const removes = value.kind === "remove";
  const shownSrc = value.kind === "upload" ? previewUrl : keepsSaved ? savedSrc : null;
  const isCover = imageKind !== "org_logo";
  const statusText =
    value.kind === "upload"
      ? `New image. ${pendingNote}`
      : removes
        ? "This image will be removed when you save the club."
        : savedSrc
          ? "Current image."
          : "No image yet.";

  const handleFile = (file: File | undefined) => {
    if (!file) return;
    onChange({ kind: "upload", file, altText: "" });
  };

  return (
    <fieldset className="space-y-2" disabled={disabled}>
      {showHeading && <legend className="text-body font-medium text-text">{label}</legend>}
      <p id={`${id}-hint`} className="text-small text-muted">
        {hint}
      </p>

      <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
        <div className="flex h-24 w-full items-center justify-center overflow-hidden rounded-control border border-border bg-surface-subtle sm:w-48">
          {shownSrc && (
            <img
              src={shownSrc}
              alt=""
              aria-hidden="true"
              className={isCover ? "h-full w-full object-cover" : "size-20 object-contain"}
            />
          )}
        </div>

        <div className="min-w-0 flex-1 space-y-2">
          <p className="text-small text-muted" role="status">
            {statusText}
          </p>
          <label htmlFor={`${id}-file`} className="block text-small font-medium text-text">
            Choose a new {label.toLowerCase()}
          </label>
          <input
            id={`${id}-file`}
            type="file"
            accept={ACCEPT}
            aria-describedby={`${id}-hint`}
            className="block w-full text-small text-text file:mr-3 file:rounded-control file:border file:border-border file:bg-surface file:px-3 file:py-2 file:text-body"
            onChange={(event) => {
              handleFile(event.target.files?.[0]);
              event.target.value = "";
            }}
          />
          <div className="flex flex-wrap gap-2">
            {value.kind === "keep" && savedSrc && (
              <Button type="button" variant="outline" onClick={() => onChange({ kind: "remove" })}>
                Remove {label.toLowerCase()}
              </Button>
            )}
            {value.kind === "remove" && (
              <Button type="button" variant="outline" onClick={() => onChange({ kind: "keep" })}>
                Keep current {label.toLowerCase()}
              </Button>
            )}
            {value.kind === "upload" && (
              <Button type="button" variant="outline" onClick={() => onChange({ kind: "keep" })}>
                Cancel new {label.toLowerCase()}
              </Button>
            )}
          </div>

          {value.kind === "upload" && askAlt && (
            <div className="space-y-1">
              <label htmlFor={`${id}-alt`} className="text-small font-medium text-text">
                {isCover ? "Describe the cover image" : "Describe the logo (optional)"}
              </label>
              <input
                id={`${id}-alt`}
                type="text"
                value={value.altText}
                maxLength={500}
                aria-required={isCover}
                placeholder={altPlaceholder}
                onChange={(event) =>
                  onChange({ kind: "upload", file: value.file, altText: event.target.value })
                }
                className={controlClassName}
              />
              <p className="text-small text-muted">
                {isCover
                  ? "Screen readers read this instead of the image."
                  : "Leave blank to use the club name."}
              </p>
            </div>
          )}

          {keepsSaved && savedSrc && savedAlt && (
            <p className="text-small text-muted">Description: {savedAlt}</p>
          )}

          {error && (
            <p role="alert" className="text-small text-danger-text">
              {error}
            </p>
          )}
        </div>
      </div>
    </fieldset>
  );
};
