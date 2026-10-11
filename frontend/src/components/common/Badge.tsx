import type React from "react";
import { cn } from "../../lib/utils";

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?:
    | "default"
    | "tech"
    | "academic"
    | "sports"
    | "arts"
    | "cultural"
    | "service"
    | "social"
    | "workshop"
    | "meeting"
    | "speaker"
    | "competition"
    | "officer"
    | "admin"
    | "success"
    | string;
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
  const variantStyles: Record<string, string> = {
    default:
      "bg-stone-100 text-stone-700 dark:bg-stone-800 dark:text-stone-300 border-stone-200/60 dark:border-stone-700/60",
    tech: "bg-blue-50 text-blue-700 dark:bg-blue-950/60 dark:text-blue-300 border-blue-200/50 dark:border-blue-800/50",
    academic:
      "bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 border-amber-200/50 dark:border-amber-800/50",
    sports:
      "bg-emerald-50 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300 border-emerald-200/50 dark:border-emerald-800/50",
    arts: "bg-purple-50 text-purple-800 dark:bg-purple-950/60 dark:text-purple-300 border-purple-200/50 dark:border-purple-800/50",
    cultural:
      "bg-orange-50 text-orange-800 dark:bg-orange-950/60 dark:text-orange-300 border-orange-200/50 dark:border-orange-800/50",
    service:
      "bg-teal-50 text-teal-800 dark:bg-teal-950/60 dark:text-teal-300 border-teal-200/50 dark:border-teal-800/50",
    social:
      "bg-pink-50 text-pink-800 dark:bg-pink-950/60 dark:text-pink-300 border-pink-200/50 dark:border-pink-800/50",
    workshop:
      "bg-sky-50 text-sky-800 dark:bg-sky-950/60 dark:text-sky-300 border-sky-200/50 dark:border-sky-800/50",
    meeting:
      "bg-stone-100 text-stone-800 dark:bg-stone-800 dark:text-stone-200 border-stone-200/50 dark:border-stone-700/50",
    speaker:
      "bg-violet-50 text-violet-800 dark:bg-violet-950/60 dark:text-violet-300 border-violet-200/50 dark:border-violet-800/50",
    competition:
      "bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 border-amber-200/50 dark:border-amber-800/50",
    officer:
      "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300 border-indigo-200/60 dark:border-indigo-800/60 font-semibold",
    admin:
      "bg-rose-50 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300 border-rose-200/60 dark:border-rose-800/60 font-semibold",
    success:
      "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300 border-emerald-200/60 dark:border-emerald-800/60",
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
