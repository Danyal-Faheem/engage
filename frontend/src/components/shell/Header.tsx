/**
 * Main application header shell with navigation links, course context banner, and user menu.
 */

import { Calendar, Compass, GraduationCap, UserCheck } from "lucide-react";
import type React from "react";
import { Link, NavLink } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { cn } from "../../lib/utils";
import { ManageMenu } from "./ManageMenu";
import { UserMenu } from "./UserMenu";

/**
 * Geometric academic crest emblem SVG in solid stone monochrome.
 */
const AcademicCrest: React.FC<{ className?: string }> = ({ className = "w-5 h-5" }) => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.8"
    strokeLinecap="round"
    strokeLinejoin="round"
    className={className}
    aria-hidden="true"
  >
    <path d="M12 2L4 5v6.5c0 5 3.5 9.5 8 10.5 4.5-1 8-5.5 8-10.5V5l-8-3z" />
    <path d="M12 7v6" />
    <path d="M9 10h6" />
  </svg>
);

export const Header: React.FC = () => {
  const contextId = useCourseContext();
  const { contexts } = useAuth();

  const matchingContext = contexts.find((c) => c.id === contextId);
  const contextTitle = matchingContext?.title || matchingContext?.label || "Course Context";

  const homePath = contextId ? `/c/${contextId}` : "/";
  const eventsPath = contextId ? `/c/${contextId}/events` : "/events";
  const involvementPath = contextId ? `/c/${contextId}/me` : "/me";

  const navLinks = [
    { label: "Clubs Directory", path: homePath, end: true, icon: <Compass className="w-4 h-4" /> },
    {
      label: "Campus Events",
      path: eventsPath,
      end: false,
      icon: <Calendar className="w-4 h-4" />,
    },
    {
      label: "My Involvement",
      path: involvementPath,
      end: false,
      icon: <UserCheck className="w-4 h-4" />,
    },
  ];

  return (
    <header className="sticky top-0 z-30 w-full bg-white/80 dark:bg-stone-900/80 backdrop-blur-md border-b border-stone-200/60 dark:border-stone-800/60 transition-colors">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between gap-2 sm:gap-4">
        {/* Brand / Logo */}
        <div className="flex items-center gap-3">
          <Link to={homePath} className="flex items-center gap-2.5 select-none">
            <div className="w-9 h-9 rounded-xl bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center shadow-xs flex-shrink-0">
              <AcademicCrest className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-baseline gap-1.5">
                <span className="font-bold text-lg tracking-tight text-stone-900 dark:text-stone-50">
                  Engage
                </span>
                <span className="hidden sm:inline text-xs text-stone-500 dark:text-stone-400 font-medium">
                  Student Life
                </span>
              </div>
            </div>
          </Link>

          {/* Active Course Context Pill */}
          {contextId && (
            <div className="hidden md:flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-500/10 text-amber-800 dark:text-amber-200 border border-amber-500/25 text-xs font-semibold ml-2">
              <GraduationCap className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" />
              <span className="truncate max-w-[180px]">{contextTitle}</span>
            </div>
          )}
        </div>

        {/* View Tabs */}
        <nav className="flex items-center gap-1 bg-stone-100/80 dark:bg-stone-800/60 p-1 rounded-xl border border-stone-200/50 dark:border-stone-700/50">
          {navLinks.map((link) => (
            <NavLink
              key={link.path}
              to={link.path}
              end={link.end}
              aria-label={link.label}
              className={({ isActive }) =>
                cn(
                  "relative flex items-center gap-2 px-2.5 sm:px-3.5 py-1.5 text-xs font-semibold rounded-lg transition-colors cursor-pointer select-none",
                  isActive
                    ? "text-stone-900 dark:text-stone-100 bg-white dark:bg-stone-900 shadow-xs border border-stone-200/60 dark:border-stone-700/60"
                    : "text-stone-600 hover:text-stone-900 dark:text-stone-300 dark:hover:text-stone-100",
                )
              }
            >
              <span className="relative z-10 flex items-center gap-1.5">
                {link.icon}
                <span className="hidden sm:inline">{link.label}</span>
              </span>
            </NavLink>
          ))}
        </nav>

        <div className="flex items-center gap-2">
          <ManageMenu />
          {/* User Menu Popover */}
          <UserMenu />
        </div>
      </div>
    </header>
  );
};
