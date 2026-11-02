/**
 * "Manage" dropdown in the top bar. Campus staff see the club and event entries; club officers
 * see only the event entry. Other users never see the trigger. Every entry opens a real screen
 * under /manage.
 */

import { CalendarPlus, ChevronDown, Settings2, Users } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { officerOrganizations, useInvolvement } from "../../hooks/useInvolvement";
import { fluidSpring, tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";

interface ManageMenuItemProps {
  to: string;
  icon: React.ReactNode;
  title: string;
  description: string;
  onSelect: () => void;
}

/**
 * One navigable row in the Manage menu.
 *
 * @param props - Destination, copy and the callback that closes the menu.
 * @returns Menu item link.
 */
const ManageMenuItem: React.FC<ManageMenuItemProps> = ({
  to,
  icon,
  title,
  description,
  onSelect,
}) => (
  <Link
    role="menuitem"
    to={to}
    onClick={onSelect}
    className="flex items-center gap-3 rounded-xl px-2.5 py-2.5 text-left transition-transform duration-75 active:scale-[0.98] hover:bg-stone-100 dark:hover:bg-stone-800/60 focus-visible:bg-stone-100 dark:focus-visible:bg-stone-800/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400"
  >
    <span className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg bg-stone-100 text-stone-700 dark:bg-stone-800 dark:text-stone-200">
      {icon}
    </span>
    <span className="min-w-0">
      <span className="block text-xs font-semibold text-stone-900 dark:text-stone-100">
        {title}
      </span>
      <span className="block text-[11px] text-stone-500 dark:text-stone-400">{description}</span>
    </span>
  </Link>
);

/**
 * Top-bar dropdown that links to the staff and officer creation screens.
 *
 * @returns Manage trigger and menu, or nothing for users without manage rights.
 */
export const ManageMenu: React.FC = () => {
  const { user } = useAuth();
  const location = useLocation();
  const isStaff = Boolean(user?.is_staff);
  const involvement = useInvolvement({ enabled: Boolean(user) && !isStaff });
  const isOfficer = officerOrganizations(involvement.data).length > 0;

  const [isOpen, setIsOpen] = useState(false);
  // Closing on navigation during render (rather than in an effect) keeps the menu from
  // staying open after browser back or forward.
  const [menuPath, setMenuPath] = useState(location.pathname);
  if (menuPath !== location.pathname) {
    setMenuPath(location.pathname);
    setIsOpen(false);
  }

  const containerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  // Close on a pointer press outside the menu.
  useEffect(() => {
    if (!isOpen) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener("mousedown", handlePointerDown);
    return () => document.removeEventListener("mousedown", handlePointerDown);
  }, [isOpen]);

  // Move focus into the menu when it opens so keyboard users start on the first item.
  useEffect(() => {
    if (isOpen) {
      menuRef.current?.querySelector<HTMLElement>("[role='menuitem']")?.focus();
    }
  }, [isOpen]);

  if (!user || (!isStaff && !isOfficer)) {
    return null;
  }

  const close = () => setIsOpen(false);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLElement>) => {
    if (event.key === "Escape") {
      close();
      triggerRef.current?.focus();
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const items = Array.from(
        menuRef.current?.querySelectorAll<HTMLElement>("[role='menuitem']") ?? [],
      );
      if (items.length === 0) return;
      event.preventDefault();
      const current = items.indexOf(document.activeElement as HTMLElement);
      const step = event.key === "ArrowDown" ? 1 : -1;
      items[(current + step + items.length) % items.length]?.focus();
    }
  };

  // Focus leaving the whole dropdown (Tab past the last item, for example) closes it.
  const handleBlur = (event: React.FocusEvent<HTMLElement>) => {
    if (!containerRef.current?.contains(event.relatedTarget as Node | null)) {
      close();
    }
  };

  return (
    <div ref={containerRef} className="relative">
      <motion.button
        ref={triggerRef}
        type="button"
        whileTap={tapScale}
        onClick={() => setIsOpen((prev) => !prev)}
        onKeyDown={handleKeyDown}
        onBlur={handleBlur}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        aria-label="Manage"
        className={cn(
          "flex items-center gap-1.5 px-2.5 py-1.5 rounded-full border text-xs font-semibold transition-colors cursor-pointer select-none",
          isOpen
            ? "bg-stone-100 dark:bg-stone-800 border-stone-300 dark:border-stone-700 text-stone-900 dark:text-stone-100"
            : "bg-white/80 dark:bg-stone-900/80 hover:bg-stone-100/90 dark:hover:bg-stone-800/90 border-stone-200/90 dark:border-stone-800 text-stone-700 dark:text-stone-200",
        )}
      >
        <Settings2 className="w-3.5 h-3.5" aria-hidden="true" />
        <span className="hidden sm:inline">Manage</span>
        <ChevronDown
          className={cn(
            "hidden sm:block w-3.5 h-3.5 text-stone-400 transition-transform duration-200",
            isOpen && "rotate-180",
          )}
          aria-hidden="true"
        />
      </motion.button>

      <AnimatePresence>
        {isOpen && (
          <motion.div
            ref={menuRef}
            role="menu"
            aria-label="Manage"
            onKeyDown={handleKeyDown}
            onBlur={handleBlur}
            initial={{ opacity: 0, scale: 0.96, y: -4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={fluidSpring}
            className="absolute right-0 top-full mt-2 w-64 sm:w-72 rounded-2xl bg-white/95 dark:bg-stone-900/95 backdrop-blur-xl border border-stone-200/90 dark:border-stone-800 shadow-xl p-1.5 z-50"
          >
            {isStaff && (
              <ManageMenuItem
                to="/manage/clubs/new"
                icon={<Users className="w-4 h-4" aria-hidden="true" />}
                title="New club"
                description="Add a campus organization"
                onSelect={close}
              />
            )}
            <ManageMenuItem
              to="/manage/events/new"
              icon={<CalendarPlus className="w-4 h-4" aria-hidden="true" />}
              title="New event"
              description={isStaff ? "Schedule under any club" : "Schedule under a club you run"}
              onSelect={close}
            />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
