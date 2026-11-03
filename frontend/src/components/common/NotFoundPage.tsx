/**
 * Not-found screen with a link back to the club list.
 */

import { Info } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";

/** Class names for a primary action that is a link. */
export const PRIMARY_LINK_CLASS =
  "inline-flex min-h-(--control-height-touch) items-center justify-center rounded-control bg-primary px-4 text-body font-semibold text-on-primary transition-colors hover:bg-primary-hover active:bg-primary-active";

/**
 * Tells the user the page does not exist and how to get back.
 *
 * @returns Left-aligned notice panel.
 */
export const NotFoundPage: React.FC = () => {
  const contextId = useCourseContext();
  const homePath = contextId ? `/c/${contextId}` : "/";

  return (
    <div className="max-w-xl space-y-4 rounded-card border border-info/30 bg-info-bg p-6 text-info-text">
      <div className="flex items-start gap-3">
        <Info className="mt-1 size-5 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <h1 className="text-title">Page not found</h1>
          <p className="text-body">
            This page does not exist or has moved. Check the address, or go to the clubs list.
          </p>
        </div>
      </div>
      <Link to={homePath} className={PRIMARY_LINK_CLASS}>
        Go to clubs
      </Link>
    </div>
  );
};
