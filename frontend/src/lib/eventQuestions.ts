/**
 * Pure helpers for RSVP questions and agreements (D4). Officers draft questions on the create form,
 * and attendees answer them in the RSVP sheet. The limits and messages mirror the server
 * (service/src/engage/events/services.py), so a pass here means the server accepts the same input.
 */

import type { EventQuestion, EventQuestionKind, EventQuestionWrite } from "../types";

/** Most questions one event can ask. */
export const MAX_QUESTIONS = 20;
/** Longest question, or agreement checkbox label, in characters. */
export const QUESTION_LABEL_MAX = 300;
/** Longest help text, or agreement text, in characters. */
export const QUESTION_HELP_MAX = 2000;
/** Most options a choice question can list. */
export const QUESTION_OPTIONS_MAX = 20;
/** Longest option, in characters. */
export const QUESTION_OPTION_MAX = 200;
/** Longest short-text answer, in characters. */
export const ANSWER_SHORT_MAX = 500;
/** Longest long-text answer, in characters. */
export const ANSWER_LONG_MAX = 4000;

/** The label of each question kind, in the order the create form lists them. */
export const QUESTION_KIND_LABELS: Record<EventQuestionKind, string> = {
  short_text: "Short answer",
  long_text: "Long answer",
  single_choice: "One choice",
  multi_choice: "Several choices",
  checkbox_ack: "Agreement checkbox",
};

/** The kinds in the order the create form lists them. */
export const QUESTION_KINDS: readonly EventQuestionKind[] = [
  "short_text",
  "long_text",
  "single_choice",
  "multi_choice",
  "checkbox_ack",
];

/** An officer's question as the create form edits it, before it is checked and sent. */
export interface QuestionDraft {
  kind: EventQuestionKind;
  /** The question text, or the checkbox text for an agreement. */
  label: string;
  /** Optional help text, or the agreement text for an agreement. */
  helpText: string;
  /** Choices for a choice question, one per line. Ignored for the other kinds. */
  options: string;
  /** Whether an RSVP must answer the question. */
  required: boolean;
}

/** Messages for the fields of a {@link QuestionDraft} that failed checks. */
export interface QuestionDraftErrors {
  label?: string;
  helpText?: string;
  options?: string;
}

/** Answers keyed by question id, as an attendee gives them. */
export type RsvpAnswers = Record<string, unknown>;

/** The outcome of checking an attendee's answers. */
export interface RsvpAnswerCheck {
  /** Answers ready to send, keyed by question id. Blank optional answers are left out. */
  answers: Record<string, unknown>;
  /** One message per question that failed, keyed by question id. */
  errors: Record<string, string>;
}

/**
 * Whether a question kind takes a list of options.
 *
 * @param kind - The question kind.
 * @returns True for a single or multi choice question.
 */
export function isChoiceKind(kind: EventQuestionKind): boolean {
  return kind === "single_choice" || kind === "multi_choice";
}

/**
 * A blank question for the create form.
 *
 * @param kind - The kind the question starts as.
 * @returns A draft with no text, no options and not required.
 */
export function newQuestionDraft(kind: EventQuestionKind = "short_text"): QuestionDraft {
  return { kind, label: "", helpText: "", options: "", required: false };
}

/**
 * The non-blank options typed into a draft: one per line, each trimmed, blank lines dropped.
 *
 * @param text - The options as typed.
 * @returns The options in order.
 */
function splitOptions(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

/**
 * The message for a choice list that breaks a rule, or undefined when it is valid. Checks run in
 * the server's order.
 *
 * @param options - Non-blank options, as {@link splitOptions} returns them.
 * @returns The message to show, or undefined.
 */
function optionsError(options: string[]): string | undefined {
  if (options.length < 2) return "Add at least two options.";
  if (options.length > QUESTION_OPTIONS_MAX) {
    return `Use at most ${QUESTION_OPTIONS_MAX} options.`;
  }
  if (options.some((option) => option.length > QUESTION_OPTION_MAX)) {
    return `Keep each option to ${QUESTION_OPTION_MAX} characters or fewer.`;
  }
  if (new Set(options).size !== options.length) return "Each option must be different.";
  return undefined;
}

/**
 * Checks one question draft the way the server will, field by field.
 *
 * @param draft - The draft as the form holds it.
 * @returns A message per field that failed. An empty object means the draft is valid.
 */
export function validateQuestionDraft(draft: QuestionDraft): QuestionDraftErrors {
  const errors: QuestionDraftErrors = {};
  const label = draft.label.trim();
  if (!label) {
    errors.label =
      draft.kind === "checkbox_ack"
        ? "Write the text of the checkbox."
        : "Write the question attendees will answer.";
  } else if (label.length > QUESTION_LABEL_MAX) {
    errors.label = `Keep the question to ${QUESTION_LABEL_MAX} characters or fewer.`;
  }
  if (draft.helpText.trim().length > QUESTION_HELP_MAX) {
    errors.helpText = `Keep the text to ${QUESTION_HELP_MAX} characters or fewer.`;
  }
  if (isChoiceKind(draft.kind)) {
    const message = optionsError(splitOptions(draft.options));
    if (message) errors.options = message;
  }
  return errors;
}

/**
 * The questions as the create request sends them, in order. Text is trimmed, empty help text is
 * left out, and options are sent only for choice questions. Check the drafts first.
 *
 * @param drafts - The drafts in display order.
 * @returns The `questions` array for the create request.
 */
export function toQuestionPayload(drafts: readonly QuestionDraft[]): EventQuestionWrite[] {
  return drafts.map((draft) => {
    const payload: EventQuestionWrite = {
      kind: draft.kind,
      label: draft.label.trim(),
      required: draft.required,
    };
    const helpText = draft.helpText.trim();
    if (helpText) payload.help_text = helpText;
    if (isChoiceKind(draft.kind)) payload.options = splitOptions(draft.options);
    return payload;
  });
}

/**
 * Whether an answer holds nothing: missing, empty or only spaces, or an empty list.
 *
 * @param value - The answer as given.
 * @returns True when the answer is blank.
 */
function isBlankAnswer(value: unknown): boolean {
  if (value === undefined || value === null) return true;
  if (typeof value === "string") return value.trim() === "";
  if (Array.isArray(value)) return value.length === 0;
  return false;
}

/** The result of checking one answer: an error, a value to send, or neither for a skipped blank. */
interface AnswerCheck {
  error?: string;
  value?: unknown;
}

/**
 * Checks one answer against its question.
 *
 * @param question - The question being answered.
 * @param value - The answer as given.
 * @returns The message when it fails, or the value to send, or nothing for a skipped blank.
 */
function checkAnswer(question: EventQuestion, value: unknown): AnswerCheck {
  const requiredMessage = "This question is required.";
  if (question.kind === "checkbox_ack") {
    if (value === true) return { value: true };
    if (value === undefined || value === null || value === false) {
      return question.required ? { error: "Tick the box to agree." } : {};
    }
    return { error: "Tick the box, or leave it empty." };
  }
  if (isBlankAnswer(value)) {
    return question.required ? { error: requiredMessage } : {};
  }
  if (question.kind === "short_text" || question.kind === "long_text") {
    if (typeof value !== "string") return { error: "Answer with text." };
    const limit = question.kind === "short_text" ? ANSWER_SHORT_MAX : ANSWER_LONG_MAX;
    const text = value.trim();
    if (text.length > limit) {
      return { error: `Keep your answer to ${limit} characters or fewer.` };
    }
    return { value: text };
  }
  if (question.kind === "single_choice") {
    if (typeof value !== "string" || !question.options.includes(value)) {
      return { error: "Choose one of the options." };
    }
    return { value };
  }
  if (question.kind === "multi_choice") {
    const chosen = Array.isArray(value) ? value : null;
    if (
      chosen === null ||
      chosen.some((item) => typeof item !== "string" || !question.options.includes(item))
    ) {
      return { error: "Choose from the options." };
    }
    if (new Set(chosen).size !== chosen.length) return { error: "Choose each option once." };
    return { value: [...chosen] };
  }
  return {};
}

/**
 * Checks an attendee's answers to every question the event asks, before the RSVP is sent. A
 * required question must be answered (an agreement must be ticked); a blank optional answer is
 * left out of the result.
 *
 * @param questions - The event's questions in display order.
 * @param answers - The answers as the sheet holds them, keyed by question id.
 * @returns The answers to send and one message per failed question.
 */
export function validateRsvpAnswers(
  questions: readonly EventQuestion[],
  answers: RsvpAnswers,
): RsvpAnswerCheck {
  const cleaned: Record<string, unknown> = {};
  const errors: Record<string, string> = {};
  for (const question of questions) {
    const check = checkAnswer(question, answers[question.id]);
    if (check.error) {
      errors[question.id] = check.error;
    } else if (check.value !== undefined) {
      cleaned[question.id] = check.value;
    }
  }
  return { answers: cleaned, errors };
}

/**
 * An answer as text for the officer roster. True reads "Yes", false "No", a list joins with
 * semicolons, and a missing answer reads as nothing. The value's own shape decides the text, so
 * the kind only labels the question and is not needed to format it.
 *
 * @param _kind - The question's kind, accepted so callers pass the same fields for every answer.
 * @param value - The answer as the API sends it.
 * @returns The text to show.
 */
export function formatAnswerValue(_kind: EventQuestionKind, value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map((item) => String(item)).join("; ");
  return String(value);
}
