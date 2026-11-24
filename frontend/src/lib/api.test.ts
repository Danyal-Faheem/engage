import { afterEach, describe, expect, it, vi } from "vitest";
import { getCsrfToken } from "./api";

describe("getCsrfToken", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("returns null when document is undefined", () => {
    vi.stubGlobal("document", undefined);

    expect(getCsrfToken()).toBeNull();
  });

  it("reads the engage_csrftoken cookie including URL-encoded values", () => {
    vi.stubGlobal("document", {
      cookie: "engage_csrftoken=abc%2B123%3D%3D; theme=neutral",
    });

    expect(getCsrfToken()).toBe("abc+123==");
  });

  it("ignores a parent-domain csrftoken cookie when both cookies exist", () => {
    vi.stubGlobal("document", {
      cookie: "csrftoken=lms-parent-token; engage_csrftoken=engage-token-123",
    });
    expect(getCsrfToken()).toBe("engage-token-123");

    vi.stubGlobal("document", {
      cookie: "engage_csrftoken=engage-token-456; csrftoken=lms-parent-token",
    });
    expect(getCsrfToken()).toBe("engage-token-456");
  });

  it("returns null when only csrftoken or a similarly named cookie exists", () => {
    vi.stubGlobal("document", {
      cookie: "csrftoken=lms-parent-token; other_engage_csrftoken=wrong-token",
    });

    expect(getCsrfToken()).toBeNull();
  });

  it("returns null when engage_csrftoken is empty", () => {
    vi.stubGlobal("document", {
      cookie: "engage_csrftoken=",
    });

    expect(getCsrfToken()).toBeNull();
  });
});
