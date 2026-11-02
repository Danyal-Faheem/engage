/**
 * Labelled form control wrapper that wires hint and error text to the control for assistive tech.
 */

import type React from "react";
import { cn } from "../../lib/utils";

/**
 * Accessibility attributes a control must receive so its label, hint and error are announced.
 */
export interface FieldA11y {
  id: string;
  "aria-invalid": true | undefined;
  "aria-describedby": string | undefined;
}

export interface FormFieldProps {
  /** Id of the control; the label points at it and hint and error ids derive from it. */
  id: string;
  label: string;
  /** Short help text shown under the control. */
  hint?: string;
  /** Server or client message for this field; marks the control invalid when present. */
  error?: string;
  /** Marks the field as optional in the label, so required fields are the unmarked default. */
  optional?: boolean;
  className?: string;
  /** Renders the control with the accessibility attributes it must receive. */
  children: (a11y: FieldA11y) => React.ReactNode;
}

/** Shared surface for text inputs, selects and textareas on manage forms. */
export const controlClassName =
  "w-full bg-stone-100/80 dark:bg-stone-900/80 text-stone-900 dark:text-stone-100 placeholder:text-stone-600 dark:placeholder:text-stone-400 text-sm rounded-xl px-3.5 py-2.5 outline-none border border-transparent focus:border-stone-300 dark:focus:border-stone-700 focus:bg-white dark:focus:bg-stone-900 focus:ring-4 focus:ring-stone-200/50 dark:focus:ring-stone-800/50 transition-all aria-[invalid=true]:border-rose-400 dark:aria-[invalid=true]:border-rose-500";

/**
 * Label, control, hint and error stacked for one form field.
 *
 * @param props - Field identity, copy and the control render function.
 * @returns Field markup with the control rendered by `children`.
 */
export const FormField: React.FC<FormFieldProps> = ({
  id,
  label,
  hint,
  error,
  optional = false,
  className,
  children,
}) => {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;

  return (
    <div className={cn("space-y-1.5", className)}>
      <label
        htmlFor={id}
        className="block text-xs font-semibold text-stone-700 dark:text-stone-300"
      >
        {label}
        {optional && (
          <span className="font-normal text-stone-500 dark:text-stone-400"> (optional)</span>
        )}
      </label>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": describedBy })}
      {hint && (
        <p id={hintId} className="text-[11px] text-stone-500 dark:text-stone-400">
          {hint}
        </p>
      )}
      {error && (
        <p id={errorId} className="text-xs font-medium text-rose-600 dark:text-rose-400">
          {error}
        </p>
      )}
    </div>
  );
};
