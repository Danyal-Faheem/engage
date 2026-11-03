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
  "w-full bg-surface-subtle text-text placeholder:text-muted text-sm rounded-xl px-3.5 py-2.5 outline-none border border-transparent focus:border-control focus:bg-surface-raised transition-all aria-[invalid=true]:border-danger/30";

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
      <label htmlFor={id} className="block text-xs font-semibold text-text">
        {label}
        {optional && <span className="font-normal text-muted"> (optional)</span>}
      </label>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": describedBy })}
      {hint && (
        <p id={hintId} className="text-[11px] text-muted">
          {hint}
        </p>
      )}
      {error && (
        <p id={errorId} className="text-xs font-medium text-danger-text">
          {error}
        </p>
      )}
    </div>
  );
};
