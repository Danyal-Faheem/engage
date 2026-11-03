/**
 * 404 Not Found screen with navigation back to the club catalog.
 */

import { Compass, MoveLeft } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { Button } from "./Button";

export const NotFoundPage: React.FC = () => {
  const contextId = useCourseContext();
  const homePath = contextId ? `/c/${contextId}` : "/";

  return (
    <div className="min-h-[60vh] flex items-center justify-center p-4">
      <div className="max-w-md w-full bg-surface-raised rounded-3xl p-8 border border-border shadow-xl text-center space-y-6">
        <div className="w-16 h-16 rounded-2xl bg-surface-subtle text-muted border border-border mx-auto flex items-center justify-center">
          <Compass className="w-8 h-8" />
        </div>

        <div className="space-y-2">
          <span className="text-xs font-bold uppercase tracking-widest px-2.5 py-1 rounded-full bg-surface-subtle text-muted">
            404 Error
          </span>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-text tracking-tight pt-2">
            Page Not Found
          </h1>
          <p className="text-sm text-muted">
            The page or resource you requested could not be located on campus. It may have moved or
            been archived.
          </p>
        </div>

        <div className="pt-2 flex justify-center">
          <Link to={homePath}>
            <Button variant="primary">
              <MoveLeft className="w-4 h-4 mr-2" />
              Return to Club Directory
            </Button>
          </Link>
        </div>
      </div>
    </div>
  );
};
