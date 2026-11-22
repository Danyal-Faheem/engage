import { describe, expect, it } from "vitest";
import { safeHttpUrl } from "./url";

describe("safeHttpUrl", () => {
  it("accepts https and http URLs", () => {
    expect(safeHttpUrl("https://lms.example.edu/courses/robotics-101")).toBe(
      "https://lms.example.edu/courses/robotics-101",
    );
    expect(safeHttpUrl("http://localhost:5173/fake_lms/")).toBe("http://localhost:5173/fake_lms/");
    expect(safeHttpUrl("  HTTPS://LMS.EXAMPLE.EDU/course?id=1#top  ")).toBe(
      "https://lms.example.edu/course?id=1#top",
    );
  });

  it("rejects javascript, data, and other non-http(s) schemes", () => {
    expect(safeHttpUrl("javascript:alert(1)")).toBeNull();
    expect(safeHttpUrl("JAVASCRIPT:alert(1)")).toBeNull();
    expect(safeHttpUrl("  javascript:void(0)  ")).toBeNull();
    expect(safeHttpUrl("data:text/html,<script>alert(1)</script>")).toBeNull();
    expect(safeHttpUrl("vbscript:msgbox(1)")).toBeNull();
    expect(safeHttpUrl("file:///etc/passwd")).toBeNull();
    expect(safeHttpUrl("mailto:student@example.edu")).toBeNull();
  });

  it("rejects malformed, relative, and empty inputs", () => {
    expect(safeHttpUrl("/courses/123")).toBeNull();
    expect(safeHttpUrl("courses/123")).toBeNull();
    expect(safeHttpUrl("//evil.example.com/path")).toBeNull();
    expect(safeHttpUrl("not a valid url")).toBeNull();
    expect(safeHttpUrl("://missing-scheme")).toBeNull();
    expect(safeHttpUrl("")).toBeNull();
    expect(safeHttpUrl("   ")).toBeNull();
    expect(safeHttpUrl(null)).toBeNull();
    expect(safeHttpUrl(undefined)).toBeNull();
  });
});
