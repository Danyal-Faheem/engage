/**
 * Splits plain text into text and link segments for announcement bodies. The input is never
 * parsed as HTML: each segment is a string, and only http and https addresses become links.
 */

/** A run of plain text, or a web address found in it. */
export type TextSegment =
  | { kind: "text"; value: string }
  | { kind: "link"; value: string; href: string };

/** An http or https address, up to the first whitespace or quote. */
const URL_PATTERN = /https?:\/\/[^\s<>"']+/g;
/** Punctuation that usually ends a sentence rather than the address. */
const TRAILING_PUNCTUATION = /[.,;:!?)\]]+$/;

/**
 * Splits plain text into text and link segments. Trailing punctuation stays outside the link, so
 * "See https://example.edu." links the address without the full stop.
 *
 * @param text - Plain text, such as an announcement body.
 * @returns Segments that, joined in order, give back the input exactly.
 */
export function splitLinks(text: string): TextSegment[] {
  const segments: TextSegment[] = [];
  let last = 0;
  for (const match of text.matchAll(URL_PATTERN)) {
    const start = match.index ?? 0;
    const raw = match[0];
    const trailing = raw.match(TRAILING_PUNCTUATION)?.[0] ?? "";
    const url = raw.slice(0, raw.length - trailing.length);
    // Require a host after the scheme, so "https://" alone stays plain text.
    if (!/^https?:\/\/[^/\s]+/.test(url)) continue;
    if (start > last) segments.push({ kind: "text", value: text.slice(last, start) });
    segments.push({ kind: "link", value: url, href: url });
    last = start + url.length;
  }
  if (last < text.length) segments.push({ kind: "text", value: text.slice(last) });
  return segments;
}
