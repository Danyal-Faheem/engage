/**
 * A club or event picture in a box of fixed size: the uploaded image, or a flat tinted fallback
 * with an optional icon when there is none.
 */

import type { LucideIcon } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { toneClassesFor } from "../../lib/tone";
import { safeAssetUrl } from "../../lib/url";
import { cn } from "../../lib/utils";

/** Props for {@link CoverImage}. */
export interface CoverImageProps {
  /** Stored image URL, or null, blank or unsafe when there is no image. */
  src: string | null | undefined;
  /** What the picture shows. An empty string marks it as decorative for assistive tech. */
  alt: string;
  /** Key the fallback tone is chosen from: the club name or the event id. */
  toneKey: string;
  /** Icon drawn on the fallback, such as the event's category icon. Omit for a plain band. */
  icon?: LucideIcon;
  /** Size of the icon on the fallback, e.g. `size-12`. Defaults to `size-8`. */
  iconClassName?: string;
  /** Fixed size or aspect ratio and borders. The picture always fills this box. */
  className?: string;
  /** Size of the fallback box when it should differ from `className`, e.g. a shorter band. */
  fallbackClassName?: string;
  /**
   * When an uploaded picture starts loading. Lazy by default; use `eager` for a picture at the top
   * of a page, which should not wait for scrolling.
   */
  loading?: "lazy" | "eager";
}

/**
 * The picture to draw: the safe source, unless that exact source already failed to load. A failed
 * picture gives way to the fallback; a different source is tried again.
 *
 * @param safeSrc - The picture's safe URL, or null when there is none.
 * @param failedSrc - The URL that last failed to load, or null.
 * @returns The URL to draw, or null to draw the fallback.
 */
export function coverImageToShow(safeSrc: string | null, failedSrc: string | null): string | null {
  return safeSrc && safeSrc !== failedSrc ? safeSrc : null;
}

/**
 * Shows an uploaded picture, or a flat tinted box with an optional icon when there is none. The
 * box keeps the same size either way, so a list never shifts when an image loads. Uploaded
 * pictures load lazily unless `loading` says otherwise. A picture that fails to load (a missing
 * or unreadable file) shows the same fallback instead of a broken image.
 *
 * @param props - The image, its alt text, the fallback key, the box size and the load priority.
 * @returns An `img`, or a decorative `div` for the fallback.
 */
export const CoverImage: React.FC<CoverImageProps> = ({
  src,
  alt,
  toneKey,
  icon: Icon,
  iconClassName = "size-8",
  className,
  fallbackClassName,
  loading = "lazy",
}) => {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const imageSrc = coverImageToShow(safeAssetUrl(src), failedSrc);
  if (imageSrc) {
    return (
      <img
        src={imageSrc}
        alt={alt}
        loading={loading}
        decoding="async"
        className={cn("object-cover", className)}
        onError={() => setFailedSrc(imageSrc)}
      />
    );
  }
  const tone = toneClassesFor(toneKey);
  return (
    <div
      aria-hidden="true"
      className={cn(
        "flex items-center justify-center",
        tone.fill,
        tone.ink,
        fallbackClassName ?? className,
      )}
    >
      {Icon && <Icon className={iconClassName} aria-hidden="true" strokeWidth={1.75} />}
    </div>
  );
};
