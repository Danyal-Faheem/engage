/**
 * Checks for the club edit form's own fields. The form turns off the browser's checks so every
 * problem is worded in the app's plain language, so each check the browser used to make lives here.
 */

import { isWebAddress } from "./clubLinks";

/** Message for a website that is not a full web address. */
export const WEBSITE_MESSAGE = "Check this link. It must be a full web address with no spaces.";

/**
 * Names the problem with the club's website. A blank website is valid, because it clears the link.
 *
 * @param value - The website as typed.
 * @returns The message to show, or null when the website can be saved.
 */
export function websiteError(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === "" || isWebAddress(trimmed) ? null : WEBSITE_MESSAGE;
}

/**
 * Names the problem with the officer contact email, which is required.
 *
 * @param value - The email as typed.
 * @returns The message to show, or null when the email can be saved.
 */
export function contactEmailError(value: string): string | null {
  const trimmed = value.trim();
  if (trimmed === "") return "Add a contact email for officers.";
  return /^[^\s@]+@[^\s@]+\.[a-z]{2,}$/i.test(trimmed)
    ? null
    : "Use an email address, such as club@campus.edu.";
}

/**
 * Names a required text box that was left blank.
 *
 * @param value - The text as typed.
 * @param message - What to say when the box is blank.
 * @returns The message to show, or null when the box has text.
 */
export function requiredTextError(value: string, message: string): string | null {
  return value.trim() === "" ? message : null;
}
