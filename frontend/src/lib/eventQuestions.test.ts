import { describe, expect, it } from "vitest";
import type { EventQuestion, EventQuestionKind } from "../types";
import {
  ANSWER_LONG_MAX,
  ANSWER_SHORT_MAX,
  formatAnswerValue,
  isChoiceKind,
  newQuestionDraft,
  QUESTION_LABEL_MAX,
  type QuestionDraft,
  toQuestionPayload,
  validateQuestionDraft,
  validateRsvpAnswers,
} from "./eventQuestions";

/**
 * A question as the API returns it, with the fields a test does not care about filled in.
 *
 * @param kind - The question kind.
 * @param overrides - Fields to change from the defaults.
 * @returns An attendee-facing question.
 */
function question(kind: EventQuestionKind, overrides: Partial<EventQuestion> = {}): EventQuestion {
  return {
    id: `q-${kind}`,
    kind,
    label: "A question",
    help_text: "",
    options: [],
    required: false,
    sort: 0,
    ...overrides,
  };
}

/**
 * A draft with defaults, so each test only states what it changes.
 *
 * @param overrides - Fields to change from the defaults.
 * @returns A question draft.
 */
function draft(overrides: Partial<QuestionDraft> = {}): QuestionDraft {
  return { ...newQuestionDraft("single_choice"), label: "Diet", ...overrides };
}

describe("isChoiceKind", () => {
  it("is true only for single and multi choice", () => {
    expect(isChoiceKind("single_choice")).toBe(true);
    expect(isChoiceKind("multi_choice")).toBe(true);
    expect(isChoiceKind("short_text")).toBe(false);
    expect(isChoiceKind("long_text")).toBe(false);
    expect(isChoiceKind("checkbox_ack")).toBe(false);
  });
});

describe("newQuestionDraft", () => {
  it("starts blank, optional, and as a short answer unless told otherwise", () => {
    expect(newQuestionDraft()).toEqual({
      kind: "short_text",
      label: "",
      helpText: "",
      options: "",
      required: false,
    });
    expect(newQuestionDraft("checkbox_ack").kind).toBe("checkbox_ack");
  });
});

describe("validateQuestionDraft", () => {
  it("accepts a labelled short answer with no options", () => {
    expect(validateQuestionDraft(draft({ kind: "short_text", options: "" }))).toEqual({});
  });

  it("requires a label, and treats spaces alone as missing", () => {
    expect(validateQuestionDraft(draft({ label: "   " })).label).toBe(
      "Write the question attendees will answer.",
    );
  });

  it("asks for the checkbox text on an agreement", () => {
    expect(validateQuestionDraft(draft({ kind: "checkbox_ack", label: "" })).label).toBe(
      "Write the text of the checkbox.",
    );
  });

  it("allows a label of exactly the maximum length and refuses one character more", () => {
    const atLimit = "x".repeat(QUESTION_LABEL_MAX);
    expect(
      validateQuestionDraft(draft({ kind: "long_text", label: atLimit })).label,
    ).toBeUndefined();
    const overLimit = `${atLimit}x`;
    expect(validateQuestionDraft(draft({ kind: "long_text", label: overLimit })).label).toBe(
      `Keep the question to ${QUESTION_LABEL_MAX} characters or fewer.`,
    );
  });

  it("refuses help text over 2000 characters", () => {
    expect(
      validateQuestionDraft(draft({ kind: "long_text", helpText: "x".repeat(2001) })).helpText,
    ).toBe("Keep the text to 2000 characters or fewer.");
  });

  it("needs at least two options for a choice question", () => {
    expect(validateQuestionDraft(draft({ options: "" })).options).toBe("Add at least two options.");
    expect(validateQuestionDraft(draft({ options: "Only one" })).options).toBe(
      "Add at least two options.",
    );
  });

  it("does not count blank lines as options, so a blank line between two options is fine", () => {
    expect(validateQuestionDraft(draft({ options: "Vegetarian\n \nVegan" }))).toEqual({});
  });

  it("fails when blank lines leave fewer than two options", () => {
    expect(validateQuestionDraft(draft({ options: "Vegetarian\n\n" })).options).toBe(
      "Add at least two options.",
    );
  });

  it("refuses more than twenty options", () => {
    const twentyOne = Array.from({ length: 21 }, (_, index) => `Option ${index + 1}`).join("\n");
    expect(validateQuestionDraft(draft({ options: twentyOne })).options).toBe(
      "Use at most 20 options.",
    );
  });

  it("refuses an option longer than 200 characters", () => {
    expect(validateQuestionDraft(draft({ options: `Yes\n${"x".repeat(201)}` })).options).toBe(
      "Keep each option to 200 characters or fewer.",
    );
  });

  it("refuses duplicate options, compared after trimming", () => {
    expect(validateQuestionDraft(draft({ options: "Vegan\nVegan " })).options).toBe(
      "Each option must be different.",
    );
  });

  it("does not check options on a kind that takes none", () => {
    expect(validateQuestionDraft(draft({ kind: "long_text", options: "one" }))).toEqual({});
  });
});

describe("toQuestionPayload", () => {
  it("trims text, splits options on lines, and keeps required", () => {
    const [payload] = toQuestionPayload([
      draft({
        label: "  Diet  ",
        options: " Vegetarian \r\n\nVegan\n",
        required: true,
      }),
    ]);
    expect(payload).toEqual({
      kind: "single_choice",
      label: "Diet",
      required: true,
      options: ["Vegetarian", "Vegan"],
    });
  });

  it("drops options for kinds that take none", () => {
    const [payload] = toQuestionPayload([
      draft({ kind: "checkbox_ack", label: "I agree", options: "Stale\nText" }),
    ]);
    expect(payload).not.toHaveProperty("options");
    expect(payload).toEqual({ kind: "checkbox_ack", label: "I agree", required: false });
  });

  it("drops empty help text and keeps non-empty help text trimmed", () => {
    const [empty, filled] = toQuestionPayload([
      draft({ kind: "short_text", helpText: "   " }),
      draft({ kind: "short_text", helpText: "  Rules apply.  " }),
    ]);
    expect(empty).not.toHaveProperty("help_text");
    expect(filled).toMatchObject({ help_text: "Rules apply." });
  });

  it("keeps the drafts in order", () => {
    const payload = toQuestionPayload([
      draft({ kind: "short_text", label: "First" }),
      draft({ kind: "checkbox_ack", label: "Second" }),
    ]);
    expect(payload.map((item) => item.label)).toEqual(["First", "Second"]);
  });
});

describe("validateRsvpAnswers", () => {
  it("passes an empty optional question with nothing in the result", () => {
    const result = validateRsvpAnswers([question("short_text")], {});
    expect(result).toEqual({ answers: {}, errors: {} });
  });

  it("requires a required short answer, and treats spaces alone as missing", () => {
    const q = question("short_text", { required: true });
    expect(validateRsvpAnswers([q], {}).errors).toEqual({ [q.id]: "This question is required." });
    expect(validateRsvpAnswers([q], { [q.id]: "   " }).errors).toEqual({
      [q.id]: "This question is required.",
    });
  });

  it("trims a short answer and sends it", () => {
    const q = question("short_text");
    expect(validateRsvpAnswers([q], { [q.id]: "  Mina  " }).answers).toEqual({ [q.id]: "Mina" });
  });

  it("accepts a short answer of exactly the limit and refuses one character more", () => {
    const q = question("short_text");
    expect(validateRsvpAnswers([q], { [q.id]: "x".repeat(ANSWER_SHORT_MAX) }).errors).toEqual({});
    expect(validateRsvpAnswers([q], { [q.id]: "x".repeat(ANSWER_SHORT_MAX + 1) }).errors).toEqual({
      [q.id]: `Keep your answer to ${ANSWER_SHORT_MAX} characters or fewer.`,
    });
  });

  it("refuses a long answer over the long limit", () => {
    const q = question("long_text");
    expect(validateRsvpAnswers([q], { [q.id]: "x".repeat(ANSWER_LONG_MAX + 1) }).errors[q.id]).toBe(
      `Keep your answer to ${ANSWER_LONG_MAX} characters or fewer.`,
    );
  });

  it("refuses a wrong type for a text answer", () => {
    const q = question("long_text");
    expect(validateRsvpAnswers([q], { [q.id]: 42 }).errors).toEqual({
      [q.id]: "Answer with text.",
    });
  });

  it("requires a single choice, and refuses an option that is not offered", () => {
    const q = question("single_choice", {
      options: ["Vegetarian", "Vegan", "None"],
      required: true,
    });
    expect(validateRsvpAnswers([q], {}).errors[q.id]).toBe("This question is required.");
    expect(validateRsvpAnswers([q], { [q.id]: "Pescatarian" }).errors[q.id]).toBe(
      "Choose one of the options.",
    );
    expect(validateRsvpAnswers([q], { [q.id]: ["Vegan"] }).errors[q.id]).toBe(
      "Choose one of the options.",
    );
  });

  it("sends a valid single choice as the chosen option", () => {
    const q = question("single_choice", { options: ["Vegetarian", "Vegan"], required: true });
    expect(validateRsvpAnswers([q], { [q.id]: "Vegan" })).toEqual({
      answers: { [q.id]: "Vegan" },
      errors: {},
    });
  });

  it("requires a multi choice to have at least one option when required", () => {
    const q = question("multi_choice", { options: ["Tea", "Coffee"], required: true });
    expect(validateRsvpAnswers([q], { [q.id]: [] }).errors[q.id]).toBe(
      "This question is required.",
    );
  });

  it("refuses a multi choice that is not a list, or that lists an option not offered", () => {
    const q = question("multi_choice", { options: ["Tea", "Coffee"] });
    expect(validateRsvpAnswers([q], { [q.id]: "Tea" }).errors[q.id]).toBe(
      "Choose from the options.",
    );
    expect(validateRsvpAnswers([q], { [q.id]: ["Tea", "Juice"] }).errors[q.id]).toBe(
      "Choose from the options.",
    );
  });

  it("refuses duplicate values in a multi choice", () => {
    const q = question("multi_choice", { options: ["Tea", "Coffee"] });
    expect(validateRsvpAnswers([q], { [q.id]: ["Tea", "Tea"] }).errors[q.id]).toBe(
      "Choose each option once.",
    );
  });

  it("sends a valid multi choice as a copy of the chosen list", () => {
    const q = question("multi_choice", { options: ["Tea", "Coffee"] });
    const chosen = ["Coffee", "Tea"];
    const result = validateRsvpAnswers([q], { [q.id]: chosen });
    expect(result.answers[q.id]).toEqual(["Coffee", "Tea"]);
    expect(result.answers[q.id]).not.toBe(chosen);
  });

  it("omits an optional blank multi choice from the answers", () => {
    const q = question("multi_choice", { options: ["Tea", "Coffee"] });
    expect(validateRsvpAnswers([q], { [q.id]: [] })).toEqual({ answers: {}, errors: {} });
  });

  it("requires an agreement to be ticked when it is required", () => {
    const q = question("checkbox_ack", { required: true });
    expect(validateRsvpAnswers([q], {}).errors[q.id]).toBe("Tick the box to agree.");
    expect(validateRsvpAnswers([q], { [q.id]: false }).errors[q.id]).toBe("Tick the box to agree.");
  });

  it("accepts a ticked agreement and sends it as true", () => {
    const q = question("checkbox_ack", { required: true });
    expect(validateRsvpAnswers([q], { [q.id]: true })).toEqual({
      answers: { [q.id]: true },
      errors: {},
    });
  });

  it("leaves an optional agreement out when it is not ticked", () => {
    const q = question("checkbox_ack", { required: false });
    expect(validateRsvpAnswers([q], { [q.id]: false })).toEqual({ answers: {}, errors: {} });
    expect(validateRsvpAnswers([q], {})).toEqual({ answers: {}, errors: {} });
  });

  it("refuses an agreement that is not a boolean", () => {
    const q = question("checkbox_ack", { required: false });
    expect(validateRsvpAnswers([q], { [q.id]: "yes" }).errors[q.id]).toBe(
      "Tick the box, or leave it empty.",
    );
  });

  it("checks every question and reports each failure by its id", () => {
    const text = question("short_text", { id: "a", required: true });
    const choice = question("single_choice", { id: "b", options: ["Yes", "No"] });
    const agreement = question("checkbox_ack", { id: "c", required: true });
    const result = validateRsvpAnswers([text, choice, agreement], { b: "Maybe" });
    expect(result.errors).toEqual({
      a: "This question is required.",
      b: "Choose one of the options.",
      c: "Tick the box to agree.",
    });
    expect(result.answers).toEqual({});
  });
});

describe("formatAnswerValue", () => {
  it("reads true as Yes and false as No", () => {
    expect(formatAnswerValue("checkbox_ack", true)).toBe("Yes");
    expect(formatAnswerValue("checkbox_ack", false)).toBe("No");
  });

  it("joins a list of choices with semicolons", () => {
    expect(formatAnswerValue("multi_choice", ["Tea", "Coffee"])).toBe("Tea; Coffee");
  });

  it("reads a missing answer as nothing", () => {
    expect(formatAnswerValue("short_text", null)).toBe("");
    expect(formatAnswerValue("short_text", undefined)).toBe("");
  });

  it("passes text through unchanged", () => {
    expect(formatAnswerValue("long_text", "Keep it short")).toBe("Keep it short");
    expect(formatAnswerValue("single_choice", "Vegan")).toBe("Vegan");
  });
});

describe("question kinds", () => {
  it("validates and sends each of the five kinds", () => {
    const kinds: EventQuestionKind[] = [
      "short_text",
      "long_text",
      "single_choice",
      "multi_choice",
      "checkbox_ack",
    ];
    const drafts = kinds.map((kind) =>
      draft({ kind, label: `Question ${kind}`, options: isChoiceKind(kind) ? "A\nB" : "" }),
    );
    for (const item of drafts) {
      expect(validateQuestionDraft(item)).toEqual({});
    }
    expect(toQuestionPayload(drafts).map((item) => item.kind)).toEqual(kinds);
  });
});
