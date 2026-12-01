/**
 * Plain text with web addresses turned into links. Text is never rendered as HTML.
 */

import type React from "react";
import { Fragment } from "react";
import { splitLinks } from "../../lib/autolink";

/** Props for {@link LinkedText}. */
export interface LinkedTextProps {
  /** Plain text to show. Only http and https addresses become links. */
  text: string;
}

/**
 * Renders plain text, with each http or https address as a link that opens in a new tab.
 *
 * @param props - The text to show.
 * @returns The text and links, as inline content for the caller's element.
 */
export const LinkedText: React.FC<LinkedTextProps> = ({ text }) => (
  <>
    {splitLinks(text).map((segment, index) =>
      segment.kind === "text" ? (
        // biome-ignore lint/suspicious/noArrayIndexKey: segments are static for one render.
        <Fragment key={index}>{segment.value}</Fragment>
      ) : (
        <a
          // biome-ignore lint/suspicious/noArrayIndexKey: segments are static for one render.
          key={index}
          href={segment.href}
          target="_blank"
          rel="noopener noreferrer"
          className="break-words text-link underline"
        >
          {segment.value}
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      ),
    )}
  </>
);
