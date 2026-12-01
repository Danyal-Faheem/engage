import { describe, expect, it } from "vitest";
import { readInlinedDemo } from "./demo";

/**
 * Builds a document-like object whose `engage-demo` element holds the given text.
 *
 * @param text - The element's text, or null for no element.
 * @returns A stand-in for the document.
 */
function pageWith(text: string | null): Document {
  return {
    getElementById: (id: string) =>
      id === "engage-demo" && text !== null ? { textContent: text } : null,
  } as unknown as Document;
}

describe("readInlinedDemo", () => {
  it("is on only when the server inlines enabled", () => {
    expect(readInlinedDemo(pageWith('{"enabled": true}'))).toBe(true);
  });

  it("is off when the flag is absent, false, or not JSON", () => {
    expect(readInlinedDemo(pageWith(null))).toBe(false);
    expect(readInlinedDemo(pageWith('{"enabled": false}'))).toBe(false);
    expect(readInlinedDemo(pageWith("not json"))).toBe(false);
    expect(readInlinedDemo(pageWith("null"))).toBe(false);
  });
});
