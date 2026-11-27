/**
 * Club logo image, or a monogram of the club's initials when it has no logo yet.
 */

import type React from "react";
import { safeAssetUrl } from "../../lib/url";
import { cn } from "../../lib/utils";

export interface OrganizationLogoProps {
  /** Club name, used for the image's alt text and to derive the monogram. */
  name: string;
  /** Logo image URL; blank for clubs created without one. */
  logoUrl?: string | null;
  /** Sizing and shape classes, supplied by the caller's layout. */
  className?: string;
  /** Text size for the monogram, for logos sized smaller than the default. */
  textClassName?: string;
  /** Set when the name is printed beside the logo, so assistive tech skips the logo. */
  decorative?: boolean;
}

/**
 * Initials of the first two words that start with a letter or digit, e.g. "Robotics & Autonomous"
 * becomes "RA". Falls back to "?" for a name with no such word.
 *
 * @param name - Club name.
 * @returns One or two uppercase characters.
 */
function monogram(name: string): string {
  const letters = name
    .split(/\s+/)
    .filter((word) => /^[\p{L}\p{N}]/u.test(word))
    .slice(0, 2)
    .map((word) => word.charAt(0));
  return letters.join("").toUpperCase() || "?";
}

/**
 * Renders a club's logo, falling back to a monogram rather than an empty image box.
 *
 * @param props - Club identity, logo URL and sizing from the caller.
 * @returns Image element or monogram tile.
 */
export const OrganizationLogo: React.FC<OrganizationLogoProps> = ({
  name,
  logoUrl,
  className,
  textClassName = "text-sm",
  decorative = false,
}) => {
  const safeLogoUrl = safeAssetUrl(logoUrl);
  if (safeLogoUrl) {
    return (
      <img
        src={safeLogoUrl}
        alt={decorative ? "" : name}
        className={cn("object-cover", className)}
        loading="lazy"
      />
    );
  }
  const tileClassName = cn(
    "flex items-center justify-center bg-surface-subtle text-muted font-bold select-none",
    textClassName,
    className,
  );
  if (decorative) {
    return (
      <span aria-hidden="true" className={tileClassName}>
        {monogram(name)}
      </span>
    );
  }
  return (
    <span role="img" aria-label={name} className={tileClassName}>
      {monogram(name)}
    </span>
  );
};
