/**
 * Explains why a course's pages are still closed to a student who has just launched from it.
 */

import { Clock, TriangleAlert } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useCourseAccess } from "../../hooks/useCourseAccess";
import { cn } from "../../lib/utils";
import { Button, buttonClasses } from "./Button";

/** Props for {@link CourseAccess}. */
export interface CourseAccessProps {
  /**
   * The page's own "not found" content, shown when there is nothing to wait for. With it, the panel
   * stands in for the page. Without it, the panel is a notice above other content.
   */
  fallback?: React.ReactNode;
}

/**
 * Says that the student is being added to the course, or that this did not work and what to do.
 * The page under it opens by itself once the student is in.
 *
 * It depends only on the student's own launch. It must never say anything about the event or club
 * that was asked for, because the student may not be allowed to know that it exists.
 *
 * @param props - The content for a page that stays closed.
 * @returns The panel, or the fallback when the student is in the course.
 */
export const CourseAccess: React.FC<CourseAccessProps> = ({ fallback }) => {
  const contextId = useCourseContext();
  const { access, checkAgain, isChecking } = useCourseAccess();
  if (access === null) return fallback;

  const isPage = fallback !== undefined;
  const Heading = isPage ? "h1" : "h2";
  const isWaiting = access === "waiting";
  const Icon = isWaiting ? Clock : TriangleAlert;

  return (
    <div
      className={cn(
        "max-w-xl space-y-4 rounded-card border p-6",
        isWaiting
          ? "border-info/30 bg-info-bg text-info-text"
          : "border-warning/30 bg-warning-bg text-warning-text",
      )}
    >
      <div className="flex items-start gap-3">
        <Icon className="mt-1 size-5 shrink-0" aria-hidden="true" />
        <div role="status" className="min-w-0 space-y-1">
          <Heading className={isPage ? "text-title" : "text-heading"}>
            {isWaiting ? "Adding you to this course" : "We could not add you to this course yet"}
          </Heading>
          <p className="text-body">
            {isWaiting
              ? "This usually takes less than a minute. This page updates by itself."
              : "Wait a few minutes, then try again or open the link in your course again. If that does not help, check that you are enrolled, or ask the course staff."}
          </p>
        </div>
      </div>
      {!isWaiting && (
        <div className="flex flex-col gap-3 sm:flex-row">
          <Button
            size="lg"
            variant={isPage ? "primary" : "outline"}
            isLoading={isChecking}
            onClick={checkAgain}
          >
            Try again
          </Button>
          {isPage && (
            <Link to={`/c/${contextId}`} className={buttonClasses("outline", "lg")}>
              Go to clubs
            </Link>
          )}
        </div>
      )}
    </div>
  );
};
