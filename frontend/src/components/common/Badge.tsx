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

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
  size?: "sm" | "md";
}

/**
 * Apple-style pill badge with soft tinted backgrounds and high legibility.
 */
export const Badge: React.FC<BadgeProps> = ({
  className,
  variant = "default",
  size = "md",
  children,
  ...props
}) => {
  const variantStyles: Record<BadgeVariant, string> = {
    default: "bg-surface-subtle text-text border-border",
    engineering_tech: "bg-neutral-bg text-neutral-text border-border",
    academic: "bg-warning-bg text-warning-text border-warning/30",
    sports_wellness: "bg-success-bg text-success-text border-success/30",
    arts_media: "bg-neutral-bg text-neutral-text border-border",
    social_community: "bg-neutral-bg text-neutral-text border-border",
    social: "bg-neutral-bg text-neutral-text border-border",
    workshop: "bg-neutral-bg text-neutral-text border-border",
    meeting: "bg-surface-subtle text-text border-border",
    speaker: "bg-neutral-bg text-neutral-text border-border",
    competition: "bg-warning-bg text-warning-text border-warning/30",
    officer: "bg-neutral-bg text-neutral-text border-border font-semibold",
    admin: "bg-danger-bg text-danger-text border-danger/30 font-semibold",
    danger: "bg-danger-bg text-danger-text border-danger/30",
    success: "bg-success-bg text-success-text border-success/30",
    course_space: "bg-neutral-bg text-neutral-text border-border font-semibold",
  };

  const selectedVariantStyle = variantStyles[variant] ?? variantStyles.default;

  const sizeStyles = {
    sm: "text-[11px] px-2 py-0.5 rounded-full font-medium tracking-tight border",
    md: "text-xs px-2.5 py-1 rounded-full font-medium tracking-tight border",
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
