import type React from "react";
import { cn } from "../../lib/utils";

/** Props for {@link Skeleton}. */
export interface SkeletonProps extends React.HTMLAttributes<HTMLDivElement> {
  variant?: "rectangle" | "circle" | "text";
}

/**
 * Loading placeholder shaped like the content it stands in for. Pulses gently, and is static
 * under `prefers-reduced-motion`. Decorative, so hidden from assistive tech; mark the loading
 * region itself with `aria-busy`.
 *
 * @param props - Shape variant and div attributes (size via `className`).
 * @returns A placeholder block.
 */
export const Skeleton: React.FC<SkeletonProps> = ({
  className,
  variant = "rectangle",
  ...props
}) => {
  const variantStyles = {
    rectangle: "rounded-card",
    circle: "rounded-full",
    text: "rounded-badge h-4 w-full",
  };

  return (
    <div
      aria-hidden="true"
      className={cn(
        "animate-pulse motion-reduce:animate-none bg-border",
        variantStyles[variant],
        className,
      )}
      {...props}
    />
  );
};
