/**
 * Browser file download helpers for blobs the API streams to the client.
 */

/**
 * Saves a blob to the user's downloads by clicking a temporary object URL link.
 *
 * @param blob - File contents to save.
 * @param filename - Suggested file name, including its extension.
 */
export function saveBlob(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(url);
}
