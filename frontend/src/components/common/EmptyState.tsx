import type React from "react";
import { cn } from "../../lib/utils";

/** Props for {@link EmptyState}. */
export interface EmptyStateProps {
  /** Optional small decorative icon shown beside the title. */
  icon?: React.ReactNode;
  /** What is empty, in plain words. */
  title: string;
  /** Why it is empty and what the user can do next, in one sentence. */
  description: string;
  /** One primary or secondary action, shown only when the user can act. */
  action?: React.ReactNode;
  /** `inline` is a compact one-line note for a list inside a larger section. */
  variant?: "block" | "inline";
  className?: string;
}

/**
 * Plain empty state: a 16px/600 title, one sentence on why and what to do, and at most one
 * action. No tile, no dashed border, no centred hero icon.
 *
 * @param props - Copy, optional icon and action.
 * @returns The empty-state block.
 */
export const EmptyState: React.FC<EmptyStateProps> = ({
  icon,
  title,
  description,
  action,
  variant = "block",
  className,
}) => {
  if (variant === "inline") {
    return (
      <p className={cn("py-3 text-small text-muted", className)}>
        <span className="font-semibold text-text">{title}</span> {description}
        {action && <span className="ml-2 inline-block align-middle">{action}</span>}
      </p>
    );
  }

  return (
    <div className={cn("max-w-prose py-8", className)}>
      <h4 className="flex items-center gap-2 text-subheading text-text">
        {icon && (
          <span className="shrink-0 text-muted [&>svg]:size-5" aria-hidden="true">
            {icon}
          </span>
        )}
        {title}
      </h4>
      <p className="mt-1 text-body text-muted">{description}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
};
