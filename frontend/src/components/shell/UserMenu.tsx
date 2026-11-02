import { useQueryClient } from "@tanstack/react-query";
import { ChevronDown, LogIn, LogOut, Shield, User } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { api } from "../../lib/api";
import { fluidSpring, microTapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";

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
 * User account menu shell popover.
 *
 * Displays user avatar, name, email, and staff badge.
 * Provides a secure CSRF-protected logout trigger to terminate the session.
 */
export const UserMenu: React.FC = () => {
  const queryClient = useQueryClient();
  const { user, isLoading } = useAuth();
  const [isOpen, setIsOpen] = useState(false);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  // Close on outside click
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    }

    if (isOpen) {
      document.addEventListener("mousedown", handleClickOutside);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, [isOpen]);

  // Close on Escape key press
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setIsOpen(false);
      }
    }

    if (isOpen) {
      document.addEventListener("keydown", handleKeyDown);
    }
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen]);

  const displayName = user?.display_name || "Campus User";
  const displayEmail = user?.email || "";
  const initials = getInitials(user?.display_name, user?.email);

  const handleLogout = async () => {
    try {
      setIsLoggingOut(true);
      await api.auth.logout();
    } catch {
      // Proceed to login even if logout request fails
    } finally {
      queryClient.clear();
      window.location.href = "/login";
    }
  };

  if (isLoading) {
    return <div className="w-8 h-8 rounded-full bg-stone-200 dark:bg-stone-800 animate-pulse" />;
  }

  if (!user) {
    return (
      <Link to="/login">
        <Button
          variant="outline"
          size="sm"
          className="text-xs font-semibold rounded-full px-3.5 py-1.5 gap-1.5 border-stone-200/90 dark:border-stone-800"
        >
          <LogIn className="w-3.5 h-3.5" />
          <span>Sign In</span>
        </Button>
      </Link>
    );
  }

  return (
    <div className="relative" ref={menuRef}>
      {/* Trigger Pill Button */}
      <motion.button
        type="button"
        whileTap={microTapScale}
        onClick={() => setIsOpen((prev) => !prev)}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        data-testid="user-menu"
        className={cn(
          "flex items-center gap-2.5 p-1 sm:px-2.5 sm:py-1.5 rounded-full border transition-all cursor-pointer select-none",
          isOpen
            ? "bg-stone-100 dark:bg-stone-800 border-stone-300 dark:border-stone-700 ring-2 ring-stone-900/10 dark:ring-stone-100/10"
            : "bg-white/80 dark:bg-stone-900/80 hover:bg-stone-100/90 dark:hover:bg-stone-800/90 border-stone-200/90 dark:border-stone-800",
        )}
      >
        {/* Avatar */}
        <div
          aria-hidden="true"
          className="w-8 h-8 rounded-full bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center font-bold text-xs select-none shadow-xs"
        >
          {initials}
        </div>

        {/* Name and role. Visually hidden on small screens but kept in the accessible name. */}
        <div className="sr-only sm:not-sr-only sm:flex flex-col items-start text-left leading-tight pr-0.5">
          <span className="text-xs font-semibold text-stone-900 dark:text-stone-100 truncate max-w-[140px]">
            {displayName}
          </span>
          <span className="text-[11px] text-stone-500 dark:text-stone-400 font-normal">
            {user?.is_staff ? "Campus Staff" : "Member"}
          </span>
        </div>

        <ChevronDown
          className={cn(
            "hidden sm:block w-3.5 h-3.5 text-stone-400 transition-transform duration-200",
            isOpen && "rotate-180 text-stone-700 dark:text-stone-200",
          )}
        />
      </motion.button>

      {/* Popover Menu */}
      <AnimatePresence>
        {isOpen && (
          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: -4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={fluidSpring}
            role="menu"
            className="absolute right-0 top-full mt-2 w-72 sm:w-80 rounded-2xl bg-white/95 dark:bg-stone-900/95 backdrop-blur-xl border border-stone-200/90 dark:border-stone-800 shadow-xl p-3 z-50 overflow-hidden"
          >
            {/* User Profile Header */}
            <div className="flex items-center gap-3 p-2.5 rounded-xl bg-stone-50 dark:bg-stone-800/60 border border-stone-200/60 dark:border-stone-700/60">
              <div className="w-10 h-10 rounded-full bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center font-bold text-sm shadow-xs flex-shrink-0">
                {initials}
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <p className="text-xs font-bold text-stone-900 dark:text-stone-100 truncate">
                    {displayName}
                  </p>
                  {user?.is_staff ? (
                    <Badge variant="admin" size="sm">
                      <Shield className="w-3 h-3 inline mr-0.5" />
                      Staff
                    </Badge>
                  ) : (
                    <Badge variant="default" size="sm">
                      <User className="w-3 h-3 inline mr-0.5" />
                      Student
                    </Badge>
                  )}
                </div>
                {displayEmail && (
                  <p className="text-[11px] text-stone-500 dark:text-stone-400 font-normal truncate mt-0.5">
                    {displayEmail}
                  </p>
                )}
              </div>
            </div>

            {/* Logout Action */}
            <div className="mt-2 pt-2 border-t border-stone-100 dark:border-stone-800">
              <button
                type="button"
                onClick={handleLogout}
                disabled={isLoggingOut}
                className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-left text-xs font-semibold text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 transition-colors cursor-pointer select-none disabled:opacity-50"
              >
                <LogOut className="w-4 h-4 flex-shrink-0" />
                <span>{isLoggingOut ? "Signing out..." : "Log out"}</span>
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
