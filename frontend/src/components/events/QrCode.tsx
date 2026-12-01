/**
 * A QR code drawn as an inline SVG. It needs no image request, prints sharply at any size and
 * keeps a light quiet zone in dark mode, so cameras can read it.
 */

import type React from "react";
import { useMemo } from "react";
import { qrPath } from "../../lib/qr";
import { cn } from "../../lib/utils";

/** Quiet zone around the modules, in modules. The QR specification asks for four. */
const QUIET_ZONE_MODULES = 4;

/** Props for {@link QrCode}. */
export interface QrCodeProps {
  /** Text to encode, such as a check-in URL or a pass token. */
  value: string;
  /** Accessible name, such as "Check-in code". */
  label: string;
  /** Extra classes for sizing, such as `w-full max-w-64`. */
  className?: string;
}

/**
 * Renders `value` as a QR code. The SVG is square and scales with its container.
 *
 * @param props - The text to encode, its accessible label and sizing classes.
 * @returns The SVG, or an alert when the text is too long to encode.
 */
export const QrCode: React.FC<QrCodeProps> = ({ value, label, className }) => {
  const drawn = useMemo(() => {
    try {
      return qrPath(value);
    } catch {
      return null;
    }
  }, [value]);

  if (!drawn) {
    return (
      <p role="alert" className="text-body text-danger-text">
        This code could not be drawn. Refresh the page and try again.
      </p>
    );
  }

  const side = drawn.size + QUIET_ZONE_MODULES * 2;
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${side} ${side}`}
      shapeRendering="crispEdges"
      className={cn("aspect-square", className)}
    >
      <rect width={side} height={side} style={{ fill: "var(--color-qr-light)" }} />
      <path
        transform={`translate(${QUIET_ZONE_MODULES} ${QUIET_ZONE_MODULES})`}
        d={drawn.d}
        style={{ fill: "var(--color-qr-dark)" }}
      />
    </svg>
  );
};
