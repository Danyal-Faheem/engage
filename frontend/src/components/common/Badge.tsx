import type React from "react";
import { cn } from "../../lib/utils";
import type { EventCategory, OrganizationCategory } from "../../types";

/** Badge tones: backend category values plus the presentational tones used across screens. */
export type BadgeVariant =
  | OrganizationCategory
  | EventCategory
  | "default"
  | "officer"
  | "admin"
  | "success"
  | "danger"
  | "course_space";

/** Props for {@link Badge}. */
export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
  size?: "sm" | "md";
}

const NEUTRAL = "bg-neutral-bg text-neutral-text border-border";

/**
 * Small label with a 4px radius and a 1px border. Categories and roles are one neutral badge
 * (the text carries the meaning); colour is reserved for the `success` and `danger` status tones.
 * Use `StatusBadge` for membership and event states.
 */
export const Badge: React.FC<BadgeProps> = ({
  className,
  variant = "default",
  size = "md",
  children,
  ...props
}) => {
  const variantStyles: Record<BadgeVariant, string> = {
    default: NEUTRAL,
    engineering_tech: NEUTRAL,
    academic: NEUTRAL,
    sports_wellness: NEUTRAL,
    arts_media: NEUTRAL,
    social_community: NEUTRAL,
    social: NEUTRAL,
    workshop: NEUTRAL,
    meeting: NEUTRAL,
    speaker: NEUTRAL,
    competition: NEUTRAL,
    officer: `${NEUTRAL} font-semibold`,
    admin: `${NEUTRAL} font-semibold`,
    danger: "bg-danger-bg text-danger-text border-danger/30",
    success: "bg-success-bg text-success-text border-success/30",
    course_space: `${NEUTRAL} font-semibold`,
  };

  const selectedVariantStyle = variantStyles[variant] ?? variantStyles.default;

  const sizeStyles = {
    sm: "text-small px-1.5 py-px rounded-badge font-medium border",
    md: "text-small px-2 py-0.5 rounded-badge font-medium border",
  };

  return (
    <span
      className={cn(
        "inline-flex items-center gap-1",
        selectedVariantStyle,
        sizeStyles[size],
        className,
      )}
      {...props}
    >
      {children}
    </span>
  );
};
