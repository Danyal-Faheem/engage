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

/** One editable row in the links field. A new row starts with both boxes empty. */
export interface ClubLinkRow {
  label: string;
  url: string;
}

/**
 * Whether a link is an https address that the browser may open.
 *
 * @param value - The link text, typed by an officer or saved by the club.
 * @returns True for an absolute https link.
 */
export function isHttpsLink(value: string): boolean {
  return safeHttpUrl(value)?.startsWith("https://") === true;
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
    if (!isHttpsLink(link.url)) {
      return "Use a link that starts with https://.";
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
  return trimmed === "" || isHttpsLink(trimmed) ? null : "Use a link that starts with https://.";
}
