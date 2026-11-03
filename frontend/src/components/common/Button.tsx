import { Loader2 } from "lucide-react";
import { type HTMLMotionProps, motion } from "motion/react";
import React from "react";
import { tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";

export interface ButtonProps extends Omit<HTMLMotionProps<"button">, "children"> {
  variant?: "primary" | "secondary" | "outline" | "ghost" | "danger";
  size?: "sm" | "md" | "lg" | "icon";
  isLoading?: boolean;
  children?: React.ReactNode;
}

/**
 * High-craft button with zero-latency press scale response and fluid transitions.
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
    const baseStyles =
      "inline-flex items-center justify-center font-medium transition-colors select-none cursor-pointer disabled:opacity-50 disabled:pointer-events-none disabled:cursor-not-allowed";

    const variantStyles = {
      primary: "bg-primary text-on-primary hover:bg-primary-hover shadow-xs",
      secondary: "bg-surface-subtle text-text hover:bg-border",
      outline: "border border-border bg-transparent text-text hover:bg-surface-subtle",
      ghost: "bg-transparent text-text hover:bg-surface-subtle",
      danger: "bg-danger text-on-danger hover:bg-danger-hover shadow-xs",
    };

    const sizeStyles = {
      sm: "text-xs px-2.5 py-1.5 rounded-lg gap-1.5",
      md: "text-sm px-4 py-2 rounded-xl gap-2",
      lg: "text-base px-5 py-2.5 rounded-xl gap-2.5",
      icon: "p-2 rounded-xl",
    };

    return (
      <motion.button
        ref={ref}
        whileTap={disabled || isLoading ? undefined : tapScale}
        className={cn(baseStyles, variantStyles[variant], sizeStyles[size], className)}
        disabled={disabled || isLoading}
        {...props}
      >
        {isLoading && <Loader2 className="w-4 h-4 animate-spin text-current" />}
        {children}
      </motion.button>
    );
  },
);

Button.displayName = "Button";
