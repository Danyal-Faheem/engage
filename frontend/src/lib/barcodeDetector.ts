/**
 * Feature check for the Shape Detection API's BarcodeDetector, which reads QR codes from a video
 * frame in browsers that ship it. TypeScript's DOM library does not declare it, so the minimum
 * used here is typed locally. Where it is missing, the scanner sheet offers search instead.
 */

/** One decoded barcode from a frame. */
export interface DetectedBarcode {
  readonly rawValue: string;
}

/** The part of a BarcodeDetector instance this app uses. */
export interface QrDetector {
  detect(source: CanvasImageSource): Promise<readonly DetectedBarcode[]>;
}

type BarcodeDetectorConstructor = new (options: { formats: string[] }) => QrDetector;

/**
 * Create a QR detector when the browser supports BarcodeDetector.
 *
 * @returns A detector that reads only QR codes, or null when the browser cannot read them.
 */
export function createQrDetector(): QrDetector | null {
  if (typeof window === "undefined") return null;
  const Detector = (window as Window & { BarcodeDetector?: BarcodeDetectorConstructor })
    .BarcodeDetector;
  if (!Detector) return null;
  try {
    return new Detector({ formats: ["qr_code"] });
  } catch {
    return null;
  }
}
