import { describe, expect, it } from "vitest";
import { contactEmailError, requiredTextError, websiteError } from "./clubFormChecks";

describe("websiteError", () => {
  it("accepts a blank website and an http or https address", () => {
    expect(websiteError("")).toBeNull();
    expect(websiteError("  ")).toBeNull();
    expect(websiteError("https://robotics.example.org")).toBeNull();
    expect(websiteError("http://robotics.example.org")).toBeNull();
  });

  it("refuses an address without a scheme, with spaces, or with a dotless host", () => {
    for (const value of ["robotics.example.org", "https://example.org/a b", "https://intranet/x"]) {
      expect(websiteError(value)).toBe(
        "Check this link. It must be a full web address with no spaces.",
      );
    }
  });
});

describe("contactEmailError", () => {
  it("asks for an email when the box is blank", () => {
    expect(contactEmailError("  ")).toBe("Add a contact email for officers.");
  });

  it("accepts an email address and refuses one without a domain", () => {
    expect(contactEmailError("club@campus.edu")).toBeNull();
    expect(contactEmailError("club@campus")).toBe("Use an email address, such as club@campus.edu.");
    expect(contactEmailError("club campus.edu")).toBe(
      "Use an email address, such as club@campus.edu.",
    );
  });
});

describe("requiredTextError", () => {
  it("names the box only when it is blank", () => {
    expect(requiredTextError(" ", "Add a short pitch for the club.")).toBe(
      "Add a short pitch for the club.",
    );
    expect(requiredTextError("Robots", "Add a short pitch for the club.")).toBeNull();
  });
});
