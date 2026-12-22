/**
 * Account menu in the top bar: who is signed in (name, email, role as text) and Log out.
 */

import { useQueryClient } from "@tanstack/react-query";
import { ChevronDown, LogIn, LogOut } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type React from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { api } from "../../lib/api";
import { quickSpring, tapScale } from "../../lib/motion";
import { removeThisDevice } from "../../lib/push";
import { clearOfflineCaches } from "../../lib/pwa";
import { cn } from "../../lib/utils";
import { Button } from "../common/Button";
import { useMenu } from "./useMenu";

/**
 * Derives two uppercase initials from a display name or email address.
 *
 * @param name - Display name string.
 * @param email - Campus email address.
 * @returns 1-2 character uppercase initials.
 */
function getInitials(name?: string | null, email?: string | null): string {
  if (name && name.trim().length > 0) {
    const parts = name.trim().split(/\s+/);
    if (parts.length >= 2 && parts[0] && parts[1]) {
      const first = parts[0][0] ?? "";
      const second = parts[1][0] ?? "";
      return `${first}${second}`.toUpperCase();
    }
    return name.trim().slice(0, 2).toUpperCase();
  }
  if (email && email.length > 0) {
    return email.slice(0, 2).toUpperCase();
  }
  return "U";
}

/**
 * Account menu: a trigger showing the user's name, and a dropdown with name, email, role and a
 * "Log out" item (CSRF-protected session logout).
 *
 * @returns The menu, a skeleton while the session loads, a Sign in link when signed out, or
 *   nothing when the session check got no answer.
 */
export const UserMenu: React.FC = () => {
  const queryClient = useQueryClient();
  const { status, user, isLoading } = useAuth();
  const menu = useMenu();
  const [isLoggingOut, setIsLoggingOut] = useState(false);

  const handleLogout = async () => {
    try {
      setIsLoggingOut(true);
      // Push and offline data belong to this learner: remove them before the session ends.
      await removeThisDevice((endpoint) => api.push.unsubscribe(endpoint)).catch(() => {});
      await clearOfflineCaches();
      await api.auth.logout();
    } catch {
      // Proceed to login even if logout request fails
    } finally {
      queryClient.clear();
      window.location.href = "/login";
    }
  };

  if (isLoading) {
    return <div className="h-8 w-8 rounded-full bg-border animate-pulse" />;
  }

  if (status === "unreachable") {
    return null;
  }

  if (!user) {
    return (
      <Link to="/login">
        <Button variant="outline" size="sm" className="gap-1.5">
          <LogIn className="h-4 w-4" aria-hidden="true" />
          <span>Sign in</span>
        </Button>
      </Link>
    );
  }

  const displayName = user.display_name || "Campus User";
  const initials = getInitials(user.display_name, user.email);
  let role = "Student";
  if (user.is_staff) role = "Staff";
  else if ((user.manages_organizations ?? []).length > 0) role = "Club officer";

  return (
    <div className="relative" ref={menu.containerRef}>
      <motion.button
        ref={menu.triggerRef}
        type="button"
        whileTap={tapScale}
        onClick={menu.toggle}
        onKeyDown={menu.onKeyDown}
        onBlur={menu.onBlur}
        aria-expanded={menu.isOpen}
        aria-haspopup="menu"
        data-testid="user-menu"
        className={cn(
          "flex min-h-11 items-center gap-2 rounded-control p-1 sm:px-2 text-text transition-colors cursor-pointer select-none hover:bg-surface-subtle",
          menu.isOpen && "bg-surface-subtle",
        )}
      >
        <span
          aria-hidden="true"
          className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-primary text-caption font-semibold text-on-primary"
        >
          {initials}
        </span>
        {/* Visible from sm up; kept in the accessible name on small screens. */}
        <span className="sr-only sm:not-sr-only max-w-40 truncate text-small font-semibold">
          {displayName}
        </span>
        <ChevronDown
          className={cn(
            "hidden sm:block h-4 w-4 text-muted transition-transform duration-200",
            menu.isOpen && "rotate-180",
          )}
          aria-hidden="true"
        />
      </motion.button>

      <AnimatePresence>
        {menu.isOpen && (
          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: -4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={quickSpring}
            onKeyDown={menu.onKeyDown}
            onBlur={menu.onBlur}
            className="absolute right-0 top-full z-50 mt-2 w-72 origin-top-right overflow-hidden rounded-card border border-border bg-surface-raised shadow-2"
          >
            <div className="px-4 py-3">
              <p className="truncate text-small font-semibold text-text">{displayName}</p>
              {user.email && <p className="truncate text-small text-muted">{user.email}</p>}
              <p className="mt-0.5 text-small text-muted">{role}</p>
            </div>
            <div
              ref={menu.menuRef}
              role="menu"
              aria-label="Account"
              className="border-t border-border p-1.5"
            >
              <button
                type="button"
                role="menuitem"
                onClick={handleLogout}
                disabled={isLoggingOut}
                className="flex min-h-11 w-full items-center gap-2.5 rounded-control px-2.5 text-left text-small font-semibold text-text transition-colors cursor-pointer select-none hover:bg-surface-subtle focus-visible:bg-surface-subtle disabled:opacity-50"
              >
                <LogOut className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
                <span>{isLoggingOut ? "Signing out..." : "Log out"}</span>
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
