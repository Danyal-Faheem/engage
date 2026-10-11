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
        "flex flex-col items-center justify-center text-center p-12 rounded-2xl border border-dashed border-stone-200 dark:border-stone-800 bg-stone-50/50 dark:bg-stone-900/40",
        className,
      )}
    >
      <div className="w-12 h-12 rounded-2xl bg-white dark:bg-stone-800 border border-stone-200/80 dark:border-stone-700/80 shadow-xs flex items-center justify-center text-stone-500 dark:text-stone-400 mb-4">
        {icon}
      </div>
      <h4 className="text-base font-semibold text-stone-900 dark:text-stone-100 tracking-tight">
        {title}
      </h4>
      <p className="text-sm text-stone-500 dark:text-stone-400 mt-1 max-w-sm">{description}</p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
};
