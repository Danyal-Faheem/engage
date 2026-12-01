import { Loader2 } from "lucide-react";
import { type HTMLMotionProps, motion } from "motion/react";
import React from "react";
import { tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";

/** Visual weight of a button. One `primary` per region; `tertiary` is a plain text action. */
export type ButtonVariant = "primary" | "secondary" | "outline" | "tertiary" | "ghost" | "danger";

/** Control size of a button. `md` is the default. */
export type ButtonSize = "sm" | "md" | "lg" | "icon";

/** Props for {@link Button}. */
export interface ButtonProps extends Omit<HTMLMotionProps<"button">, "children"> {
  /**
   * `primary` filled, `secondary` outline in the brand colour, `outline` neutral outline,
   * `tertiary` (alias `ghost`) text only, `danger` destructive fill.
   */
  variant?: ButtonVariant;
  /** `md` is the 40px control height (44px on touch); `lg` is always 44px. */
  size?: ButtonSize;
  /** Shows a spinner and disables the button without changing its width. */
  isLoading?: boolean;
  children?: React.ReactNode;
}

const baseStyles =
  "relative inline-flex items-center whitespace-nowrap justify-center font-semibold transition-colors select-none cursor-pointer rounded-control disabled:opacity-50 disabled:pointer-events-none disabled:cursor-not-allowed";

const variantStyles: Record<ButtonVariant, string> = {
  primary:
    "min-h-(--control-height-touch) bg-primary text-on-primary hover:bg-primary-hover active:bg-primary-active",
  secondary:
    "border border-primary bg-surface text-link hover:bg-surface-tint active:bg-surface-tint",
  outline: "border border-control bg-surface text-text hover:bg-surface-subtle",
  tertiary: "bg-transparent text-link hover:bg-surface-subtle",
  ghost: "bg-transparent text-link hover:bg-surface-subtle",
  danger: "bg-danger text-on-danger hover:bg-danger-hover",
};

const sizeStyles: Record<ButtonSize, string> = {
  sm: "min-h-8 pointer-coarse:min-h-(--control-height-touch) text-small px-3 gap-1.5",
  md: "min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) text-body px-4 gap-2",
  lg: "min-h-(--control-height-touch) text-body px-5 gap-2.5",
  icon: "size-(--control-height) pointer-coarse:size-(--control-height-touch) p-0",
};

/**
 * Class names for a button-styled control. {@link Button} uses it, and so does a link that
 * navigates, so both render the same box. Pass `"w-full"` or other layout classes as `className`.
 *
 * @param variant - Visual weight; defaults to `primary`.
 * @param size - Control size; defaults to `md`.
 * @param className - Extra classes, merged last so they win over the defaults.
 * @returns The merged Tailwind class string.
 */
export function buttonClasses(
  variant: ButtonVariant = "primary",
  size: ButtonSize = "md",
  className?: string,
): string {
  return cn(baseStyles, sizeStyles[size], variantStyles[variant], className);
}

/**
 * Neutral button with immediate press feedback (`whileTap` 0.97).
 *
 * Primary actions are always at least 44px tall; other buttons grow from 40px to 44px on coarse
 * pointers. While loading, the label stays in layout (hidden) so the width never jumps.
 */
export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  (
    {
      className,
      variant = "primary",
      size = "md",
      isLoading = false,
      disabled,
      children,
      ...props
    },
    ref,
  ) => {
    return (
      <motion.button
        ref={ref}
        whileTap={disabled || isLoading ? undefined : tapScale}
        className={buttonClasses(variant, size, className)}
        disabled={disabled || isLoading}
        aria-busy={isLoading || undefined}
        {...props}
      >
        {isLoading && (
          <span className="absolute inset-0 flex items-center justify-center" aria-hidden="true">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          </span>
        )}
        {isLoading ? (
          <span className="inline-flex items-center justify-center gap-[inherit] opacity-0">
            {children}
          </span>
        ) : (
          children
        )}
      </motion.button>
    );
  },
);

Button.displayName = "Button";
