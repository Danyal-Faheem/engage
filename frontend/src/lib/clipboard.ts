/**
 * Copies plain text to the system clipboard when the Clipboard API is available.
 *
 * @param text - Text to write to the clipboard.
 * @returns True when the write succeeded, or false if the API is unavailable or rejected.
 */
export async function copyToClipboard(text: string): Promise<boolean> {
  if (typeof navigator === "undefined" || !navigator?.clipboard?.writeText) {
    return false;
  }
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
