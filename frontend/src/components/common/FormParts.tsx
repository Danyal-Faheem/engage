/**
 * Structural pieces shared by the manage forms: fieldset section, error summary and sticky footer.
 */

import type React from "react";
import { useEffect, useRef } from "react";
import { cn } from "../../lib/utils";
import { Alert } from "./Alert";

/** Props for {@link FormSection}. */
export interface FormSectionProps {
  /** Short group name shown as the legend, e.g. "Basics". */
  legend: string;
  children: React.ReactNode;
}

/**
 * A titled group of related fields, rendered as a real `fieldset` so assistive tech announces the
 * group name.
 *
 * @param props - Legend and fields.
 * @returns The fieldset markup.
 */
export const FormSection: React.FC<FormSectionProps> = ({ legend, children }) => (
  <fieldset className="min-w-0 space-y-5 border-0 p-0">
    <legend className="mb-1 border-b border-border pb-2 text-subheading text-text w-full">
      {legend}
    </legend>
    {children}
  </fieldset>
);

/** One failed field in a {@link FormErrorSummary}. */
export interface FormErrorItem {
  /** Id of the control the message belongs to. */
  id: string;
  label: string;
  message: string;
}

/** Props for {@link FormErrorSummary}. */
export interface FormErrorSummaryProps {
  errors: FormErrorItem[];
  /** Message that belongs to no field. */
  formError?: string;
}

/**
 * Alert at the top of a form listing every rejected field. Each entry moves focus to its control.
 *
 * @param props - Field errors and an optional form-level message.
 * @returns The alert, or nothing when there is no error.
 */
export const FormErrorSummary: React.FC<FormErrorSummaryProps> = ({ errors, formError }) => {
  if (errors.length === 0 && !formError) return null;
  const title =
    errors.length > 0
      ? `Fix ${errors.length} ${errors.length === 1 ? "field" : "fields"} to continue`
      : undefined;
  return (
    <Alert variant="danger" title={title}>
      {formError && <p>{formError}</p>}
      {errors.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-5">
          {errors.map((item) => (
            <li key={item.id}>
              <a
                href={`#${item.id}`}
                className="font-medium underline"
                onClick={(event) => {
                  event.preventDefault();
                  document.getElementById(item.id)?.focus();
                }}
              >
                {item.label}
              </a>
              : {item.message}
            </li>
          ))}
        </ul>
      )}
    </Alert>
  );
};

/** Props for {@link FormFooter}. */
export interface FormFooterProps {
  /** Cancel and the single primary action. */
  children: React.ReactNode;
  /** Optional note on the left, such as what happens after saving. */
  note?: React.ReactNode;
  className?: string;
}

/**
 * Sticky footer holding Cancel and the form's one primary action. It pads for the device safe area
 * and sets `scroll-padding-bottom` on the document so a focused field is never hidden behind it. It
 * has the colour of the page, and its buttons are as tall as the primary one.
 *
 * @param props - Actions and optional note.
 * @returns The footer bar.
 */
export const FormFooter: React.FC<FormFooterProps> = ({ children, note, className }) => {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const bar = ref.current;
    if (!bar) return;
    const root = document.documentElement;
    const previous = root.style.scrollPaddingBottom;
    const measure = (): void => {
      root.style.scrollPaddingBottom = `${bar.offsetHeight}px`;
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(bar);
    return () => {
      observer.disconnect();
      root.style.scrollPaddingBottom = previous;
    };
  }, []);

  return (
    <div
      ref={ref}
      className={cn(
        "sticky bottom-0 z-20 flex flex-wrap items-center justify-between gap-3 border-t border-border bg-surface-subtle pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]",
        className,
      )}
    >
      <div className="min-w-0 text-small text-muted">{note}</div>
      <div className="flex gap-2">{children}</div>
    </div>
  );
};
