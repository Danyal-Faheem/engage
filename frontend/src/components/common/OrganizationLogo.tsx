/**
 * Club logo image, or a monogram of the club's initials on its fallback tone when it has no logo.
 */

import type React from "react";
import { monogramFor, toneClassesFor } from "../../lib/tone";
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
 * Renders a club's logo. Without one it shows the club's initials on a tone chosen from the name,
 * so the same club always gets the same colour, rather than an empty box.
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
  const tone = toneClassesFor(name);
  const tileClassName = cn(
    "flex items-center justify-center font-bold select-none",
    tone.fill,
    tone.ink,
    textClassName,
    className,
  );
  if (decorative) {
    return (
      <span aria-hidden="true" className={tileClassName}>
        {monogramFor(name)}
      </span>
    );
  }
  return (
    <span role="img" aria-label={name} className={tileClassName}>
      {monogramFor(name)}
    </span>
  );
};
