/**
 * The questions an attendee answers before an RSVP or a waitlist join (D4). It is a bottom sheet on
 * a phone and a dialog on a wider screen (see Modal). Each question takes one column: a text box, a
 * choice group or an agreement that the attendee ticks. Answers are checked before the sheet sends
 * them, and the server's messages for a refused RSVP show next to the question they belong to.
 */

import { CircleAlert } from "lucide-react";
import type React from "react";
import { useEffect, useId, useRef, useState } from "react";
import { type RsvpAnswers, validateRsvpAnswers } from "../../lib/eventQuestions";
import type { EventQuestion } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName } from "../common/FormField";
import { Modal } from "../common/Modal";

/** The action the answers are sent with: an RSVP, or joining a full event's waitlist. */
export type RsvpSheetAction = "rsvp" | "waitlist";

/** Server messages from a refused RSVP: one per question id, and one for the whole form. */
export interface RsvpServerErrors {
  fields: Record<string, string>;
  formError: string | null;
}

/** Props for {@link RsvpQuestionsSheet}. */
export interface RsvpQuestionsSheetProps {
  /** Whether the sheet is open. */
  isOpen: boolean;
  /** The action the sheet completes; it sets the heading and the submit label. */
  action: RsvpSheetAction;
  /** The event's title, shown under the heading. */
  eventTitle: string;
  /** The event's questions in display order. */
  questions: EventQuestion[];
  /** Whether the RSVP request is in flight. */
  isPending: boolean;
  /** Messages from the last refused RSVP. */
  serverErrors: RsvpServerErrors;
  /** Called with the checked answers once every question passes. */
  onSubmit: (answers: RsvpAnswers) => void;
  /** Called when the attendee closes the sheet without sending. */
  onClose: () => void;
}

/** Heading and submit label for each action. */
const ACTION_TEXT: Record<RsvpSheetAction, { heading: string; submit: string }> = {
  rsvp: { heading: "Before you RSVP", submit: "RSVP" },
  waitlist: { heading: "Before you join the waitlist", submit: "Join waitlist" },
};

/** Props for the form inside the sheet. */
interface SheetFormProps {
  questions: EventQuestion[];
  submitLabel: string;
  isPending: boolean;
  serverErrors: RsvpServerErrors;
  onSubmit: (answers: RsvpAnswers) => void;
}

/**
 * A message under a field, with an icon so the problem is not carried by colour alone.
 *
 * @param props - The element id and the message.
 * @returns The error line.
 */
const FieldError: React.FC<{ id: string; message: string }> = ({ id, message }) => (
  <p id={id} className="flex items-start gap-1.5 text-small font-medium text-danger-text">
    <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
    <span>{message}</span>
  </p>
);

/**
 * The answers form. It holds the answers and the client messages, so both reset each time the
 * sheet opens: the sheet unmounts this form when it closes.
 *
 * @param props - The questions, the submit label and the request state.
 * @returns The form.
 */
const SheetForm: React.FC<SheetFormProps> = ({
  questions,
  submitLabel,
  isPending,
  serverErrors,
  onSubmit,
}) => {
  const baseId = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const [answers, setAnswers] = useState<RsvpAnswers>({});
  const [clientErrors, setClientErrors] = useState<Record<string, string>>({});
  const [failedAttempts, setFailedAttempts] = useState(0);

  // After a check fails, move focus to the first field that needs attention.
  useEffect(() => {
    if (failedAttempts === 0) return;
    formRef.current?.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
  }, [failedAttempts]);

  const setAnswer = (questionId: string, value: unknown): void => {
    setAnswers((prev) => ({ ...prev, [questionId]: value }));
    // A changed answer drops its own client message; the server's message stays until the next send.
    setClientErrors((prev) =>
      Object.fromEntries(Object.entries(prev).filter(([key]) => key !== questionId)),
    );
  };

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    const result = validateRsvpAnswers(questions, answers);
    setClientErrors(result.errors);
    if (Object.keys(result.errors).length > 0) {
      setFailedAttempts((count) => count + 1);
      return;
    }
    onSubmit(result.answers);
  };

  return (
    <form ref={formRef} noValidate onSubmit={handleSubmit} className="space-y-6">
      {serverErrors.formError && <Alert variant="danger">{serverErrors.formError}</Alert>}

      {questions.map((question) => {
        const fieldId = `${baseId}-${question.id}`;
        const helpId = `${fieldId}-help`;
        const errorId = `${fieldId}-error`;
        const message = clientErrors[question.id] ?? serverErrors.fields[question.id];
        const describedBy = [question.help_text ? helpId : null, message ? errorId : null]
          .filter(Boolean)
          .join(" ");
        const invalid = message ? true : undefined;
        // An agreement has no help element; its tick box is described by its Required line and error.
        const requiredId = `${fieldId}-required`;
        const agreementDescribedBy =
          [question.required ? requiredId : null, message ? errorId : null]
            .filter(Boolean)
            .join(" ") || undefined;
        const value = answers[question.id];

        if (question.kind === "short_text" || question.kind === "long_text") {
          const isLong = question.kind === "long_text";
          return (
            <div key={question.id} className="space-y-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <label htmlFor={fieldId} className="text-body font-semibold text-text">
                  {question.label}
                </label>
                {question.required && <span className="text-small text-muted">Required</span>}
              </div>
              {question.help_text && (
                <p id={helpId} className="text-small text-muted">
                  {question.help_text}
                </p>
              )}
              {isLong ? (
                <textarea
                  id={fieldId}
                  rows={4}
                  value={typeof value === "string" ? value : ""}
                  aria-required={question.required || undefined}
                  aria-invalid={invalid}
                  aria-describedby={describedBy || undefined}
                  onChange={(e) => setAnswer(question.id, e.target.value)}
                  className={`${controlClassName} resize-y`}
                />
              ) : (
                <input
                  id={fieldId}
                  type="text"
                  value={typeof value === "string" ? value : ""}
                  aria-required={question.required || undefined}
                  aria-invalid={invalid}
                  aria-describedby={describedBy || undefined}
                  onChange={(e) => setAnswer(question.id, e.target.value)}
                  className={controlClassName}
                />
              )}
              {message && <FieldError id={errorId} message={message} />}
            </div>
          );
        }

        if (question.kind === "single_choice" || question.kind === "multi_choice") {
          const isMulti = question.kind === "multi_choice";
          const chosen: string[] = Array.isArray(value) ? value : [];
          return (
            <fieldset key={question.id} className="min-w-0 space-y-2 border-0 p-0">
              <legend className="mb-1 flex flex-wrap items-baseline gap-x-2 text-body font-semibold text-text">
                <span>{question.label}</span>
                {question.required && (
                  <span className="text-small font-normal text-muted">Required</span>
                )}
              </legend>
              {question.help_text && (
                <p id={helpId} className="text-small text-muted">
                  {question.help_text}
                </p>
              )}
              <div className="space-y-1">
                {question.options.map((option, index) => {
                  const optionId = `${fieldId}-${index}`;
                  const checked = isMulti ? chosen.includes(option) : value === option;
                  return (
                    <label
                      key={option}
                      htmlFor={optionId}
                      className="flex min-h-11 cursor-pointer items-center gap-3 rounded-control px-1"
                    >
                      <input
                        id={optionId}
                        type={isMulti ? "checkbox" : "radio"}
                        name={fieldId}
                        value={option}
                        checked={checked}
                        aria-invalid={invalid}
                        aria-describedby={describedBy || undefined}
                        onChange={(e) => {
                          if (!isMulti) {
                            setAnswer(question.id, option);
                            return;
                          }
                          const next = e.target.checked
                            ? [...chosen, option]
                            : chosen.filter((item) => item !== option);
                          setAnswer(question.id, next);
                        }}
                        className="size-4 shrink-0 accent-primary"
                      />
                      <span className="text-body text-text">{option}</span>
                    </label>
                  );
                })}
              </div>
              {message && <FieldError id={errorId} message={message} />}
            </fieldset>
          );
        }

        // An agreement: the text to read in a scrolling box, then the tick box with its label.
        return (
          <div key={question.id} className="space-y-2">
            {question.help_text && (
              <section
                aria-label={`Agreement text: ${question.label}`}
                // biome-ignore lint/a11y/noNoninteractiveTabindex: the box scrolls, so a keyboard user must be able to focus it to read the whole agreement.
                tabIndex={0}
                className="max-h-48 overflow-y-auto whitespace-pre-line rounded-control border border-border bg-surface-subtle p-3 text-small text-text"
              >
                {question.help_text}
              </section>
            )}
            {question.required && (
              <p id={requiredId} className="text-small text-muted">
                Required
              </p>
            )}
            <label className="flex min-h-11 cursor-pointer items-start gap-3 py-1">
              <input
                id={fieldId}
                type="checkbox"
                checked={value === true}
                aria-required={question.required || undefined}
                aria-invalid={invalid}
                aria-describedby={agreementDescribedBy || undefined}
                onChange={(e) => setAnswer(question.id, e.target.checked)}
                className="mt-0.5 size-4 shrink-0 accent-primary"
              />
              <span className="text-body text-text">{question.label}</span>
            </label>
            {message && <FieldError id={errorId} message={message} />}
          </div>
        );
      })}

      <Button type="submit" size="lg" isLoading={isPending} className="w-full">
        {submitLabel}
      </Button>
    </form>
  );
};

/**
 * The sheet that asks an attendee's questions before an RSVP or a waitlist join. The attendee sees
 * every question at once, in one column. A required question must be answered, and an agreement
 * must be ticked, before the sheet sends anything. Closing the sheet discards the answers.
 *
 * @param props - Open state, the action, the event's questions and the request state.
 * @returns The sheet, or nothing while it is closed.
 */
export const RsvpQuestionsSheet: React.FC<RsvpQuestionsSheetProps> = ({
  isOpen,
  action,
  eventTitle,
  questions,
  isPending,
  serverErrors,
  onSubmit,
  onClose,
}) => {
  const text = ACTION_TEXT[action];
  return (
    <Modal isOpen={isOpen} onClose={onClose} title={text.heading} subtitle={eventTitle}>
      <SheetForm
        questions={questions}
        submitLabel={text.submit}
        isPending={isPending}
        serverErrors={serverErrors}
        onSubmit={onSubmit}
      />
    </Modal>
  );
};
