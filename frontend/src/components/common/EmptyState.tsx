import type React from "react";
import { cn } from "../../lib/utils";

export interface EmptyStateProps {
  icon: React.ReactNode;
  title: string;
  description: string;
  action?: React.ReactNode;
  className?: string;
}

/**
 * Empty state screen representation with subtle icon container and clear guidance.
 */
export const EmptyState: React.FC<EmptyStateProps> = ({
  icon,
  title,
  description,
  action,
  className,
}) => {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center text-center p-12 rounded-2xl border border-dashed border-border bg-surface-subtle",
        className,
      )}
    >
      <div className="w-12 h-12 rounded-2xl bg-surface-raised border border-border shadow-xs flex items-center justify-center text-muted mb-4">
        {icon}
      </div>
      <h4 className="text-base font-semibold text-text tracking-tight">{title}</h4>
      <p className="text-sm text-muted mt-1 max-w-sm">{description}</p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
};
