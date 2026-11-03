/**
 * Access-denied screen for manage routes the signed-in user is not allowed to open.
 */

import { CircleAlert } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { PRIMARY_LINK_CLASS } from "./NotFoundPage";

/** Props for {@link ForbiddenPage}. */
export interface ForbiddenPageProps {
  title: string;
  description: string;
}

/**
 * Shows why a page is unavailable to the current user, with a way back to the club list.
 *
 * @param props - Heading and explanation for the denied access.
 * @returns Left-aligned notice panel.
 */
export const ForbiddenPage: React.FC<ForbiddenPageProps> = ({ title, description }) => {
  const contextId = useCourseContext();
  const homePath = contextId ? `/c/${contextId}` : "/";

  return (
    <div className="max-w-xl space-y-4 rounded-card border border-danger/30 bg-danger-bg p-6 text-danger-text">
      <div className="flex items-start gap-3">
        <CircleAlert className="mt-1 size-5 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <h1 className="text-title">{title}</h1>
          <p className="text-body">{description}</p>
        </div>
      </div>
      <Link to={homePath} className={PRIMARY_LINK_CLASS}>
        Go to clubs
      </Link>
    </div>
  );
};
