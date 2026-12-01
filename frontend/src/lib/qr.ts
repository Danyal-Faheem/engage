/**
 * Turns text into QR module geometry for an inline SVG. Drawing happens in the component, so the
 * code needs no image request and prints sharply at any size.
 */

import { create } from "qrcode";

/** A QR code as one SVG path, measured in modules. */
export interface QrPath {
  /** Modules per side, excluding the quiet zone. */
  size: number;
  /** SVG path data with one unit square per dark module. */
  d: string;
}

/**
 * Encode text as QR modules with medium error correction.
 *
 * @param text - The text to encode, such as a check-in URL or a pass token.
 * @returns The module count and the path that fills the dark modules.
 * @throws Error when the text is too long for any QR version.
 */
export function qrPath(text: string): QrPath {
  const { modules } = create(text, { errorCorrectionLevel: "M" });
  const { size } = modules;
  let d = "";
  for (let row = 0; row < size; row += 1) {
    for (let col = 0; col < size; col += 1) {
      if (modules.get(row, col) === 1) {
        d += `M${col} ${row}h1v1h-1z`;
      }
    }
  }
  return { size, d };
}
