/**
 * App header: the institution logo or name (default "Engage") and menus in one sticky bar, then (when launched from a course)
 * the course context bar, then the three primary tabs. Rendered on every page of the shell.
 */

import type React from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useBrand } from "../../hooks/useBrand";
import { NavTabs } from "../common/Tabs";
import { CourseBar } from "./CourseBar";
import { ManageMenu } from "./ManageMenu";
import { NotificationBell } from "./NotificationBell";
import { UserMenu } from "./UserMenu";

/**
 * Header, course context bar and primary navigation tabs ("Clubs / Events / My activity").
 *
 * Only the header bar is sticky; the tabs scroll with the page so they never cost vertical space
 * on a phone. The page sets `scroll-padding-top` so focused elements are not hidden under it.
 *
 * @returns The shell chrome above the page content.
 */
export const Header: React.FC = () => {
  const contextId = useCourseContext();
  const { contexts, user } = useAuth();
  const course = contextId ? contexts.find((c) => c.id === contextId) : undefined;

  const brand = useBrand();
  const [logoFailed, setLogoFailed] = useState<string | null>(null);
  const showLogo = brand.logoUrl !== null && logoFailed !== brand.logoUrl;

  const base = contextId ? `/c/${contextId}` : "";
  const tabs = [
    { label: "Clubs", to: base || "/", end: true },
    { label: "Events", to: `${base}/events` },
    { label: "My activity", to: `${base}/me` },
  ];

  return (
    <>
      {/* Colours come from the header tokens (--header-*) so a preset can restyle the bar. Presets
          must not add a shadow here: the neutral header is flat by design (DESIGN.md). */}
      <header className="print:hidden sticky top-0 z-30 w-full border-b border-(--header-border) bg-(--header-bg) text-(color:--header-fg)">
        <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-3 px-4 sm:px-6 lg:px-8">
          <Link
            to={base || "/"}
            className="inline-flex min-h-11 select-none items-center text-heading font-bold tracking-tight text-(color:--header-fg)"
          >
            {showLogo ? (
              <img
                src={brand.logoUrl ?? undefined}
                alt={brand.name}
                onError={() => setLogoFailed(brand.logoUrl)}
                className="h-8 w-auto max-w-40 object-contain"
              />
            ) : (
              brand.name
            )}
          </Link>
          <div className="flex items-center gap-2">
            {user && <NotificationBell />}
            <ManageMenu />
            <UserMenu />
          </div>
        </div>
      </header>
      {contextId && (
        <div className="print:hidden">
          <CourseBar
            title={course?.title || course?.label || "Course"}
            code={course?.title ? course.label : null}
            backUrl={course?.return_url ?? null}
          />
        </div>
      )}
      <div className="print:hidden border-b border-border bg-surface">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <NavTabs label="Primary" items={tabs} className="border-b-0" />
        </div>
      </div>
    </>
  );
};
