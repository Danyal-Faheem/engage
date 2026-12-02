/**
 * Client-side checks and request building for club logo and cover uploads.
 *
 * The server re-validates every file (format is sniffed from its bytes, not its name), so these
 * checks only give an early, readable message before the upload starts.
 */

/** Largest file the server accepts, in bytes (5 MB). */
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;

/** MIME types the server decodes. SVG is never accepted. */
export const ACCEPTED_IMAGE_TYPES: readonly string[] = [
  "image/png",
  "image/jpeg",
  "image/webp",
  "image/gif",
];

/**
 * Value of the `kind` field of a media upload: a club logo, a club cover, or the picture of one
 * event. An event cover belongs to the club that hosts the event.
 */
export type MediaKind = "org_logo" | "org_cover" | "event_cover";

/**
 * Describes why a file cannot be uploaded, or returns null when it can.
 *
 * @param file - The chosen file, reduced to the fields the check reads.
 * @param file.type - MIME type reported by the browser.
 * @param file.size - Size in bytes.
 * @returns A sentence for the person to read, or null when the file is acceptable.
 */
export function imageFileProblem(file: { type: string; size: number }): string | null {
  if (file.size === 0) {
    return "That file is empty. Choose a different image.";
  }
  if (!ACCEPTED_IMAGE_TYPES.includes(file.type)) {
    return "Choose a PNG, JPEG, WebP or GIF image.";
  }
  if (file.size > MAX_IMAGE_BYTES) {
    return "Images must be 5 MB or smaller.";
  }
  return null;
}

/**
 * Builds the multipart body for `POST /api/v1/media/`.
 *
 * @param input - Upload target and content.
 * @param input.organization - Organization id the image is for.
 * @param input.kind - Logo or cover.
 * @param input.file - The chosen image.
 * @param input.altText - Description for screen readers; trimmed before sending.
 * @returns FormData with the fields the endpoint reads.
 */
export function mediaUploadForm(input: {
  organization: string;
  kind: MediaKind;
  file: File;
  altText: string;
}): FormData {
  const form = new FormData();
  form.append("organization", input.organization);
  form.append("kind", input.kind);
  form.append("file", input.file);
  form.append("alt_text", input.altText.trim());
  return form;
}
