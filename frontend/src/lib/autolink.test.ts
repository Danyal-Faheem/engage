import { describe, expect, it } from "vitest";
import { splitLinks } from "./autolink";

const links = (text: string) => splitLinks(text).filter((segment) => segment.kind === "link");

describe("splitLinks", () => {
  it("links http and https addresses and keeps the surrounding text", () => {
    expect(splitLinks("Sign up at https://campus.edu/rsvp today")).toEqual([
      { kind: "text", value: "Sign up at " },
      { kind: "link", value: "https://campus.edu/rsvp", href: "https://campus.edu/rsvp" },
      { kind: "text", value: " today" },
    ]);
  });

  it("keeps trailing punctuation outside the link", () => {
    expect(splitLinks("Details at https://campus.edu/a.")).toEqual([
      { kind: "text", value: "Details at " },
      { kind: "link", value: "https://campus.edu/a", href: "https://campus.edu/a" },
      { kind: "text", value: "." },
    ]);
    expect(splitLinks("(see https://campus.edu/a)")).toEqual([
      { kind: "text", value: "(see " },
      { kind: "link", value: "https://campus.edu/a", href: "https://campus.edu/a" },
      { kind: "text", value: ")" },
    ]);
  });

  it("links every address in one body", () => {
    const found = links("Slides https://a.edu/x and form http://b.edu/y, thanks");
    expect(found.map((segment) => segment.value)).toEqual(["https://a.edu/x", "http://b.edu/y"]);
  });

  it("never links javascript, data or bare scheme text", () => {
    expect(links("click javascript:alert(1) or data:text/html,x")).toEqual([]);
    expect(links("just https:// on its own")).toEqual([]);
  });

  it("keeps HTML as literal text", () => {
    const text = '<script>alert(1)</script> <a href="https://evil.example">x</a>';
    const segments = splitLinks(text);
    expect(segments.map((segment) => segment.value).join("")).toBe(text);
    expect(links(text).map((segment) => segment.value)).toEqual(["https://evil.example"]);
  });

  it("gives back the input exactly when joined", () => {
    const text = "Line one\nhttps://a.edu/1\n\nLine three https://b.edu/2!";
    expect(
      splitLinks(text)
        .map((segment) => segment.value)
        .join(""),
    ).toBe(text);
  });
});
