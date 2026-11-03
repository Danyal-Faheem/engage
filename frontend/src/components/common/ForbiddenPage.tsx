/**
 * Access-denied screen for manage routes the signed-in user is not allowed to open.
 */

import { MoveLeft, ShieldAlert } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { Button } from "./Button";

export interface ForbiddenPageProps {
  title: string;
  description: string;
}

/**
 * Shows why a page is unavailable to the current user, with a way back to the directory.
 *
 * @param props - Heading and explanation for the denied access.
 * @returns Centered access-denied panel.
 */
export const ForbiddenPage: React.FC<ForbiddenPageProps> = ({ title, description }) => {
  const contextId = useCourseContext();
  const homePath = contextId ? `/c/${contextId}` : "/";

  return (
    <div className="min-h-[60vh] flex items-center justify-center p-4">
      <div className="max-w-md w-full bg-surface-raised rounded-3xl p-8 border border-border shadow-xl text-center space-y-6">
        <div className="w-16 h-16 rounded-2xl bg-danger-bg text-danger-text border border-danger/30 mx-auto flex items-center justify-center">
          <ShieldAlert className="w-8 h-8" aria-hidden="true" />
        </div>

        <div className="space-y-2">
          <h1 className="text-2xl font-extrabold text-text tracking-tight">{title}</h1>
          <p className="text-sm text-muted">{description}</p>
        </div>

        <div className="pt-2 flex justify-center">
          <Link to={homePath}>
            <Button variant="primary">
              <MoveLeft className="w-4 h-4 mr-2" aria-hidden="true" />
              Return to Club Directory
            </Button>
          </Link>
        </div>
      </div>
    </div>
  );
};
