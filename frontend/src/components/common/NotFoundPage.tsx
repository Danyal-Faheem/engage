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
      <div className="max-w-md w-full bg-white dark:bg-stone-900 rounded-3xl p-8 border border-stone-200/90 dark:border-stone-800 shadow-xl text-center space-y-6">
        <div className="w-16 h-16 rounded-2xl bg-stone-100 dark:bg-stone-800 text-stone-500 dark:text-stone-400 border border-stone-200 dark:border-stone-700 mx-auto flex items-center justify-center">
          <Compass className="w-8 h-8" />
        </div>

        <div className="space-y-2">
          <span className="text-xs font-bold uppercase tracking-widest px-2.5 py-1 rounded-full bg-stone-100 dark:bg-stone-800 text-stone-600 dark:text-stone-300">
            404 Error
          </span>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight pt-2">
            Page Not Found
          </h1>
          <p className="text-sm text-stone-500 dark:text-stone-400">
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
