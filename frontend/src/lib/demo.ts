/**
 * Demo mode: the flag the server inlines into demo pages.
 */

/**
 * Reads the demo flag that the server inlines as `<script id="engage-demo">` when it runs in demo
 * mode. Reading it from the page means the demo banner is there from the first paint.
 *
 * @param doc - The document to read. Defaults to the page.
 * @returns True only when the server says the page is a demo.
 */
export function readInlinedDemo(doc: Document = document): boolean {
  try {
    const text = doc.getElementById("engage-demo")?.textContent;
    const raw: unknown = text ? JSON.parse(text) : null;
    return (
      typeof raw === "object" && raw !== null && (raw as { enabled?: unknown }).enabled === true
    );
  } catch {
    return false;
  }
}
