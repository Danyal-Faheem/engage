import { describe, expect, it } from "vitest";
import {
  imageFileProblem,
  MAX_IMAGE_BYTES,
  mediaUploadForm,
  type RememberedUpload,
  uploadOnce,
} from "./media";

describe("imageFileProblem", () => {
  it("accepts the raster formats the server decodes", () => {
    for (const type of ["image/png", "image/jpeg", "image/webp", "image/gif"]) {
      expect(imageFileProblem({ type, size: 1024 })).toBeNull();
    }
  });

  it("refuses SVG and other types before any upload", () => {
    expect(imageFileProblem({ type: "image/svg+xml", size: 1024 })).toBe(
      "Choose a PNG, JPEG, WebP or GIF image.",
    );
    expect(imageFileProblem({ type: "application/pdf", size: 1024 })).toBe(
      "Choose a PNG, JPEG, WebP or GIF image.",
    );
  });

  it("refuses empty files and files over 5 MB, including exactly 5 MB plus one byte", () => {
    expect(imageFileProblem({ type: "image/png", size: 0 })).toMatch(/empty/);
    expect(imageFileProblem({ type: "image/png", size: MAX_IMAGE_BYTES })).toBeNull();
    expect(imageFileProblem({ type: "image/png", size: MAX_IMAGE_BYTES + 1 })).toBe(
      "Images must be 5 MB or smaller.",
    );
  });
});

describe("mediaUploadForm", () => {
  it("sends the target, kind and trimmed alt text with the file", () => {
    const file = new File([new Uint8Array([1, 2, 3])], "logo.png", { type: "image/png" });
    const form = mediaUploadForm({
      organization: "org-1",
      kind: "org_cover",
      file,
      altText: "  Team photo  ",
    });
    expect(form.get("organization")).toBe("org-1");
    expect(form.get("kind")).toBe("org_cover");
    expect(form.get("alt_text")).toBe("Team photo");
    expect((form.get("file") as File).name).toBe("logo.png");
  });
});

describe("uploadOnce", () => {
  const picture = new File([new Uint8Array([1, 2, 3])], "cover.webp", { type: "image/webp" });

  /**
   * An upload that counts its calls and returns a new asset id each time.
   *
   * @returns The upload function and the counter it updates.
   */
  function countingUpload(): { upload: () => Promise<{ id: string }>; calls: () => number } {
    let count = 0;
    return {
      upload: async () => {
        count += 1;
        return { id: `asset-${count}` };
      },
      calls: () => count,
    };
  }

  it("sends a file once and hands back the same asset on a retry", async () => {
    const memo: { current: RememberedUpload<{ id: string }> | null } = { current: null };
    const { upload, calls } = countingUpload();
    const target = { file: picture, organization: "club-1" };

    expect(await uploadOnce(memo, target, upload)).toEqual({ id: "asset-1" });
    expect(await uploadOnce(memo, target, upload)).toEqual({ id: "asset-1" });
    expect(calls()).toBe(1);
  });

  it("sends the file again for another club or another file", async () => {
    const memo: { current: RememberedUpload<{ id: string }> | null } = { current: null };
    const { upload, calls } = countingUpload();

    await uploadOnce(memo, { file: picture, organization: "club-1" }, upload);
    await uploadOnce(memo, { file: picture, organization: "club-2" }, upload);
    const other = new File([new Uint8Array([9])], "other.webp", { type: "image/webp" });
    expect(await uploadOnce(memo, { file: other, organization: "club-2" }, upload)).toEqual({
      id: "asset-3",
    });
    expect(calls()).toBe(3);
  });

  it("does not remember an upload that failed, so the next try sends it", async () => {
    const memo: { current: RememberedUpload<{ id: string }> | null } = { current: null };
    let attempts = 0;
    const upload = async (): Promise<{ id: string }> => {
      attempts += 1;
      if (attempts === 1) throw new Error("rejected");
      return { id: "asset-2" };
    };
    const target = { file: picture, organization: "club-1" };

    await expect(uploadOnce(memo, target, upload)).rejects.toThrow("rejected");
    expect(await uploadOnce(memo, target, upload)).toEqual({ id: "asset-2" });
    expect(attempts).toBe(2);
  });
});
