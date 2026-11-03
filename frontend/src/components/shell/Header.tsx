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
 * Geometric academic crest emblem SVG in a single solid colour.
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
    <header className="sticky top-0 z-30 w-full bg-surface-raised backdrop-blur-md border-b border-border transition-colors">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between gap-2 sm:gap-4">
        {/* Brand / Logo */}
        <div className="flex items-center gap-3">
          <Link to={homePath} className="flex items-center gap-2.5 select-none">
            <div className="w-9 h-9 rounded-xl bg-primary text-on-primary flex items-center justify-center shadow-xs flex-shrink-0">
              <AcademicCrest className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-baseline gap-1.5">
                <span className="font-bold text-lg tracking-tight text-text">Engage</span>
                <span className="hidden sm:inline text-xs text-muted font-medium">
                  Student Life
                </span>
              </div>
            </div>
          </Link>

          {/* Active Course Context Pill */}
          {contextId && (
            <div className="hidden md:flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-warning-bg text-warning-text border border-warning/30 text-xs font-semibold ml-2">
              <GraduationCap className="w-3.5 h-3.5 text-warning-text" />
              <span className="truncate max-w-[180px]">{contextTitle}</span>
            </div>
          )}
        </div>

        {/* View Tabs */}
        <nav className="flex items-center gap-1 bg-surface-subtle p-1 rounded-xl border border-border">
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
                    ? "text-text bg-surface-raised shadow-xs border border-border"
                    : "text-muted hover:text-text",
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
