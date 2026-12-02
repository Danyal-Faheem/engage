/**
 * Pure helpers for a club's links and group chat link: turning saved links into editable rows,
 * tidying the rows before they are saved, and naming the first problem with a link.
 */

import type { ClubLink } from "../types";
import { safeHttpUrl } from "./url";

/** Most links a club may show on its profile (the API limit). */
export const MAX_CLUB_LINKS = 3;

/** Longest link name the API accepts. */
export const CLUB_LINK_LABEL_MAX_LENGTH = 40;

/** Control and format characters (line breaks, zero-width, bidi overrides) a name may not hold. */
const HIDDEN_CHARACTER = /[\p{Cc}\p{Cf}]/u;

/** The message for any link the API would refuse. It matches the server's wording. */
const LINK_ADDRESS_MESSAGE = "Check this link. It must be a full https:// address with no spaces.";

/** One editable row in the links field. A new row starts with both boxes empty. */
export interface ClubLinkRow {
  label: string;
  url: string;
}

/**
 * Whether a link name has visible text and no hidden characters. Line breaks, zero-width characters
 * and bidi overrides can hide or reorder what a student reads, so the API refuses them too.
 *
 * @param label - The trimmed link name.
 * @returns True when the name can be shown as it is typed.
 */
export function isVisibleLinkName(label: string): boolean {
  return !HIDDEN_CHARACTER.test(label) && /\S/.test(label);
}

/**
 * Whether the host of an address has the shape the API accepts: a name with a dot, `localhost`, or
 * an IPv6 literal, and no underscore. The browser's URL parser takes dotless hosts and underscores
 * that the API refuses, so the form checks them separately.
 *
 * @param trimmed - The address as typed, trimmed. Any whitespace inside it is refused.
 * @param href - The normalized address from {@link safeHttpUrl}.
 * @returns True when the address has an accepted host.
 */
function hasAcceptedShape(trimmed: string, href: string): boolean {
  if (/\s/.test(trimmed)) return false;
  const host = new URL(href).hostname;
  if (host.includes("_")) return false;
  return host === "localhost" || host.startsWith("[") || host.includes(".");
}

/**
 * Whether a website is an http or https address with a host the API accepts.
 *
 * @param value - The website as typed, trimmed or not.
 * @returns True for an absolute web address with an accepted host.
 */
export function isWebAddress(value: string): boolean {
  const trimmed = value.trim();
  const href = safeHttpUrl(trimmed);
  return href !== null && hasAcceptedShape(trimmed, href);
}

/**
 * Whether a link is an https address that the browser may open and the API accepts.
 *
 * @param value - The link text, typed by an officer or saved by the club.
 * @returns True for an absolute https link with an accepted host.
 */
export function isHttpsLink(value: string): boolean {
  const trimmed = value.trim();
  const href = safeHttpUrl(trimmed);
  return href?.startsWith("https://") === true && hasAcceptedShape(trimmed, href);
}

/**
 * Turns the club's saved links into editable rows, in the same order.
 *
 * @param links - The saved links, or undefined when the club has none.
 * @returns One row per saved link.
 */
export function toLinkRows(links: readonly ClubLink[] | undefined): ClubLinkRow[] {
  return (links ?? []).map((link) => ({ label: link.label, url: link.url }));
}

/**
 * Trims every row and drops the rows where both boxes are blank. A row with only one box filled
 * is kept, so {@link linkRowsError} can say what is missing.
 *
 * @param rows - The rows as the officer left them.
 * @returns The links to save, in order.
 */
export function cleanLinkRows(rows: readonly ClubLinkRow[]): ClubLink[] {
  return rows
    .map((row) => ({ label: row.label.trim(), url: row.url.trim() }))
    .filter((row) => row.label !== "" || row.url !== "");
}

/**
 * Names the first problem with the rows, in words the officer can act on.
 *
 * @param rows - The rows as the officer left them.
 * @returns The message to show, or null when the rows can be saved.
 */
export function linkRowsError(rows: readonly ClubLinkRow[]): string | null {
  const links = cleanLinkRows(rows);
  if (links.length > MAX_CLUB_LINKS) {
    return `Add up to ${MAX_CLUB_LINKS} links.`;
  }
  for (const link of links) {
    if (link.label === "" || link.url === "") {
      return "Fill in both the name and the link, or remove the row.";
    }
    if (link.label.length > CLUB_LINK_LABEL_MAX_LENGTH) {
      return `Keep link names to ${CLUB_LINK_LABEL_MAX_LENGTH} characters or fewer.`;
    }
    if (!isVisibleLinkName(link.label)) {
      return "Use visible characters in the link name, with no line breaks or hidden characters.";
    }
    if (!isHttpsLink(link.url)) {
      return LINK_ADDRESS_MESSAGE;
    }
  }
  return null;
}

/**
 * Names the problem with the group chat link. A blank link is valid, because it clears the link.
 *
 * @param value - The chat link as typed.
 * @returns The message to show, or null when the link can be saved.
 */
export function chatLinkError(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === "" || isHttpsLink(trimmed) ? null : LINK_ADDRESS_MESSAGE;
}
