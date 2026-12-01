import { describe, expect, it } from "vitest";
import { imageFileProblem, MAX_IMAGE_BYTES, mediaUploadForm } from "./media";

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
