/**
 * Route guards for /manage screens. The server enforces the same rules; these only decide what
 * the browser shows so that unauthorized users get an explanation instead of a failed form.
 */

import type React from "react";
import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { officerOrganizations, useInvolvement } from "../../hooks/useInvolvement";
import { ForbiddenPage } from "../common/ForbiddenPage";
import { Skeleton } from "../common/Skeleton";

/**
 * Loading placeholder shown while the guard decides whether to render its screen.
 *
 * @returns Skeleton shaped like a form page.
 */
export const ManageLoading: React.FC = () => (
  <div className="max-w-2xl mx-auto space-y-6" aria-busy="true" aria-live="polite">
    <Skeleton className="w-48 h-8 rounded-lg" />
    <Skeleton className="w-full h-96 rounded-3xl" />
  </div>
);

/**
 * Redirects anonymous visitors to login, then renders children only for campus staff.
 *
 * @param props - Screen to protect.
 * @returns The guarded screen, a skeleton, a login redirect, or the access-denied screen.
 */
export const RequireStaff: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { user, isLoading } = useAuth();
  const location = useLocation();

  if (isLoading) return <ManageLoading />;
  if (!user) {
    const next = encodeURIComponent(`${location.pathname}${location.search}`);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  if (!user.is_staff) {
    return (
      <ForbiddenPage
        title="Staff access required"
        description="Only campus staff can create clubs. If you need this access, ask a campus administrator."
      />
    );
  }
  return <>{children}</>;
};

/**
 * Lets campus staff and club officers reach the event form. Officers get it only when they hold
 * an active officer role in at least one club; everyone else sees the access-denied screen.
 *
 * @param props - Screen to protect.
 * @returns The guarded screen, a skeleton, a login redirect, or an access-denied screen.
 */
export const RequireEventManager: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { user, isLoading } = useAuth();
  const location = useLocation();
  const involvement = useInvolvement({ enabled: Boolean(user) && !user?.is_staff });

  if (isLoading) return <ManageLoading />;
  if (!user) {
    const next = encodeURIComponent(`${location.pathname}${location.search}`);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  if (user.is_staff) return <>{children}</>;
  if (involvement.isError) {
    return (
      <ForbiddenPage
        title="Could not check your access"
        description="Reload the page to try again. If this keeps happening, contact campus support."
      />
    );
  }
  if (involvement.isPending) return <ManageLoading />;
  if (officerOrganizations(involvement.data).length === 0) {
    return (
      <ForbiddenPage
        title="Officer access required"
        description="Only campus staff and officers of a club can schedule events."
      />
    );
  }
  return <>{children}</>;
};
