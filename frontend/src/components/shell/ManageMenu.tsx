/**
 * "Manage" dropdown in the top bar. Campus staff see the club and event entries; club officers
 * see only the event entry. Other users never see the trigger. Every entry opens a real screen
 * under /manage.
 */

import {
  CalendarPlus,
  ChartNoAxesColumn,
  ChevronDown,
  ClipboardCheck,
  Flag,
  HeartPulse,
  Settings2,
  Upload,
  Users,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type React from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { quickSpring, tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import { useMenu } from "./useMenu";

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
    className="flex min-h-11 items-center gap-3 rounded-control px-2.5 py-2 text-left hover:bg-surface-subtle focus-visible:bg-surface-subtle"
  >
    <span className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-control bg-surface-subtle text-text">
      {icon}
    </span>
    <span className="min-w-0">
      <span className="block text-small font-semibold text-text">{title}</span>
      <span className="block text-small text-muted">{description}</span>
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
  const menu = useMenu();
  const isStaff = Boolean(user?.is_staff);
  const isOfficer = (user?.manages_organizations ?? []).length > 0;

  if (!user || (!isStaff && !isOfficer)) {
    return null;
  }

  return (
    <div ref={menu.containerRef} className="relative">
      <motion.button
        ref={menu.triggerRef}
        type="button"
        whileTap={tapScale}
        onClick={menu.toggle}
        onKeyDown={menu.onKeyDown}
        onBlur={menu.onBlur}
        aria-expanded={menu.isOpen}
        aria-haspopup="menu"
        aria-label="Manage"
        className={cn(
          "flex min-h-11 items-center gap-1.5 rounded-control border border-border px-3 text-small font-semibold text-text transition-colors cursor-pointer select-none hover:bg-surface-subtle",
          menu.isOpen && "bg-surface-subtle",
        )}
      >
        <Settings2 className="h-4 w-4" aria-hidden="true" />
        <span>Manage</span>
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
            ref={menu.menuRef}
            role="menu"
            aria-label="Manage"
            onKeyDown={menu.onKeyDown}
            onBlur={menu.onBlur}
            initial={{ opacity: 0, scale: 0.96, y: -4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={quickSpring}
            className="absolute right-0 top-full z-50 mt-2 w-64 origin-top-right rounded-card border border-border bg-surface-raised p-1.5 shadow-2 sm:w-72"
          >
            {isStaff && (
              <ManageMenuItem
                to="/manage/clubs/new"
                icon={<Users className="h-4 w-4" aria-hidden="true" />}
                title="New club"
                description="Add a campus organization"
                onSelect={menu.close}
              />
            )}
            {isStaff && (
              <ManageMenuItem
                to="/manage/club-reviews"
                icon={<ClipboardCheck className="h-4 w-4" aria-hidden="true" />}
                title="Club applications and renewals"
                description="Approve, ask for changes or decline"
                onSelect={menu.close}
              />
            )}
            <ManageMenuItem
              to="/manage/events/new"
              icon={<CalendarPlus className="h-4 w-4" aria-hidden="true" />}
              title="New event"
              description={isStaff ? "Schedule under any club" : "Schedule under a club you run"}
              onSelect={menu.close}
            />
            {isStaff && (
              <ManageMenuItem
                to="/manage/event-review"
                icon={<ClipboardCheck className="h-4 w-4" aria-hidden="true" />}
                title="Event review"
                description="Approve events officers submit"
                onSelect={menu.close}
              />
            )}
            {isStaff && (
              <ManageMenuItem
                to="/manage/flagged-content"
                icon={<Flag className="h-4 w-4" aria-hidden="true" />}
                title="Flagged content"
                description="Updates, events and clubs flagged by members"
                onSelect={menu.close}
              />
            )}
            {isStaff && (
              <ManageMenuItem
                to="/manage/reports"
                icon={<ChartNoAxesColumn className="h-4 w-4" aria-hidden="true" />}
                title="Reports"
                description="Campus activity, check-ins and downloads"
                onSelect={menu.close}
              />
            )}
            {isStaff && (
              <ManageMenuItem
                to="/manage/import"
                icon={<Upload className="h-4 w-4" aria-hidden="true" />}
                title="Import data"
                description="Clubs, people and history from another system"
                onSelect={menu.close}
              />
            )}
            {isStaff && (
              <ManageMenuItem
                to="/manage/setup"
                icon={<HeartPulse className="h-4 w-4" aria-hidden="true" />}
                title="Setup health"
                description="Problems with this install and first steps"
                onSelect={menu.close}
              />
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
