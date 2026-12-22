/**
 * Labelled form control wrapper that wires hint and error text to the control for assistive tech.
 */

import { CircleAlert } from "lucide-react";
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

/** Props for {@link FormField}. */
export interface FormFieldProps {
  /** Id of the control; the label points at it and hint and error ids derive from it. */
  id: string;
  label: string;
  /** Short help text shown under the control. */
  hint?: React.ReactNode;
  /** Server or client message for this field; marks the control invalid when present. */
  error?: string;
  /** Marks the field as optional in the label, so required fields are the unmarked default. */
  optional?: boolean;
  className?: string;
  /** Renders the control with the accessibility attributes it must receive. */
  children: (a11y: FieldA11y) => React.ReactNode;
}

/**
 * Shared surface for text inputs, selects and textareas on manage forms: white fill, 1px control
 * border, 16px text.
 */
export const controlClassName =
  "w-full min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) bg-surface text-text placeholder:text-muted text-body rounded-control px-3.5 py-2 border border-control focus:border-primary transition-colors aria-[invalid=true]:border-danger disabled:bg-surface-subtle disabled:text-muted";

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
    <div className={cn("space-y-1", className)}>
      <label htmlFor={id} className="block text-body font-semibold text-text">
        {label}
        {optional && <span className="font-normal text-muted"> (optional)</span>}
      </label>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": describedBy })}
      {hint && (
        <p id={hintId} className="text-small text-muted">
          {hint}
        </p>
      )}
      {error && (
        <p
          id={errorId}
          className="flex items-start gap-1.5 text-small font-medium text-danger-text"
        >
          <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </p>
      )}
    </div>
  );
};
