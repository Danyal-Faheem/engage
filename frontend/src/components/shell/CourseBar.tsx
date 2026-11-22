/**
 * Course context bar: tells a learner who arrived from an LMS course which course they are in and
 * (when the launch data provides one) how to get back.
 */

import { ArrowLeft } from "lucide-react";
import type React from "react";
import { safeHttpUrl } from "../../lib/url";

/** Props for {@link CourseBar}. */
export interface CourseBarProps {
  /** Course name as sent by the LMS. */
  title: string;
  /** Course code or label, shown in parentheses when it adds information. */
  code?: string | null;
  /**
   * Absolute LMS URL of the course. Only pass a URL the launch data actually provides; without
   * one the bar still names the course but offers no link.
   */
  backUrl?: string | null;
}

/**
 * One-line bar under the header: `Course name (CODE)` and, when `backUrl` is set, a
 * "Back to course" link. On narrow screens the text truncates to a single line and the link
 * collapses to a back arrow (its name stays "Back to course"). It is never hidden.
 *
 * @param props - Course name, code and optional LMS return URL.
 * @returns The context bar.
 */
export const CourseBar: React.FC<CourseBarProps> = ({ title, code, backUrl }) => {
  const name = code && code !== title ? `${title} (${code})` : title;
  const safeBackUrl = safeHttpUrl(backUrl);
  return (
    <div
      data-testid="course-bar"
      className="border-b border-border bg-surface-tint text-small text-text"
    >
      <div className="mx-auto flex min-h-10 max-w-7xl items-center gap-2 px-4 sm:px-6 lg:px-8">
        {safeBackUrl && (
          <a
            href={safeBackUrl}
            className="inline-flex min-h-11 min-w-11 flex-shrink-0 items-center justify-center gap-1.5 px-2 -ml-2 font-semibold text-link hover:underline sm:order-last sm:ml-auto sm:min-w-0 sm:justify-start sm:px-0"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            <span className="sr-only sm:not-sr-only">Back to course</span>
          </a>
        )}
        <p className="min-w-0 truncate" title={name}>
          <span className="sr-only">Course: </span>
          {name}
        </p>
      </div>
    </div>
  );
};
