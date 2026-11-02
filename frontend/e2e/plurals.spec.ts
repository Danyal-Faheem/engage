import { expect, test } from "@playwright/test";
import { pluralize } from "../src/lib/utils";

test.describe("pluralize", () => {
  test("uses the singular only for exactly one", () => {
    expect(pluralize(0, "member")).toBe("members");
    expect(pluralize(1, "member")).toBe("member");
    expect(pluralize(2, "member")).toBe("members");
  });

  test("accepts an explicit plural form", () => {
    expect(pluralize(1, "enrolled member", "enrolled members")).toBe("enrolled member");
    expect(pluralize(3, "enrolled member", "enrolled members")).toBe("enrolled members");
  });
});
