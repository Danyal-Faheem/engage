/**
 * Returns an HTTP or HTTPS URL string safe for rendering in an anchor `href`, or `null` when the
 * value is empty, malformed, relative, or uses another scheme such as `javascript:` or `data:`.
 *
 * @param rawUrl - Candidate URL string, or `null`/`undefined`.
 * @returns The normalized URL from `URL.href`, or `null` when rejected.
 */
export function safeHttpUrl(rawUrl: string | null | undefined): string | null {
  if (!rawUrl) return null;
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
    return null;
  } catch {
    return null;
  }
}
