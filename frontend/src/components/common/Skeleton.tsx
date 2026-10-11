import type React from "react";
import { cn } from "../../lib/utils";

export interface SkeletonProps extends React.HTMLAttributes<HTMLDivElement> {
  variant?: "rectangle" | "circle" | "text";
}

/**
 * Shimmering loading skeleton placeholder for cards and content.
 */
export const Skeleton: React.FC<SkeletonProps> = ({
  className,
  variant = "rectangle",
  ...props
}) => {
  const variantStyles = {
    rectangle: "rounded-xl",
    circle: "rounded-full",
    text: "rounded-md h-4 w-full",
  };

  return (
    <div
      className={cn(
        "animate-pulse bg-stone-200/70 dark:bg-stone-800/70",
        variantStyles[variant],
        className,
      )}
      {...props}
    />
  );
};
