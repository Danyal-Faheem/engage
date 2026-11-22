import { afterEach, describe, expect, it, vi } from "vitest";
import { copyToClipboard } from "./clipboard";

describe("copyToClipboard", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("writes text to the clipboard and returns true when available", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    await expect(copyToClipboard("482913")).resolves.toBe(true);
    expect(writeText).toHaveBeenCalledWith("482913");
  });

  it("returns false when navigator.clipboard is unavailable", async () => {
    vi.stubGlobal("navigator", {});

    await expect(copyToClipboard("482913")).resolves.toBe(false);
  });

  it("returns false when writeText rejects", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("Permission denied"));
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    await expect(copyToClipboard("482913")).resolves.toBe(false);
    expect(writeText).toHaveBeenCalledWith("482913");
  });
});
