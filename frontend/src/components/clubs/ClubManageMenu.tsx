/**
 * The single "Manage club" menu on a club profile: Edit club for officers, Archive club for staff.
 */

import { Archive, ChartNoAxesColumn, ChevronDown, Pencil, Settings2 } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type React from "react";
import { Link } from "react-router-dom";
import { quickSpring, tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import { useMenu } from "../shell/useMenu";

/** Props for {@link ClubManageMenu}. */
export interface ClubManageMenuProps {
  /** Show Edit club (officers and staff). */
  canEdit: boolean;
  /** Show Archive club (staff only). */
  canArchive: boolean;
  /** Link to the club's reports. Omit it when the viewer may not read them. */
  reportsHref?: string;
  onEdit: () => void;
  onArchive: () => void;
}

const ITEM =
  "flex min-h-11 w-full items-center gap-2.5 rounded-control px-2.5 py-2 text-left text-small font-semibold hover:bg-surface-subtle focus-visible:bg-surface-subtle cursor-pointer";

/**
 * Dropdown that keeps the officer actions of a club in one place, so the profile header shows one
 * control instead of a row of buttons. Arrow keys, Escape and focus return come from `useMenu`.
 *
 * @param props - Which actions the viewer may use and their handlers.
 * @returns The menu, or nothing when the viewer has no actions.
 */
export const ClubManageMenu: React.FC<ClubManageMenuProps> = ({
  canEdit,
  canArchive,
  reportsHref,
  onEdit,
  onArchive,
}) => {
  const menu = useMenu();
  if (!canEdit && !canArchive && !reportsHref) return null;

  const choose = (action: () => void) => () => {
    menu.close();
    action();
  };

  return (
    <div ref={menu.containerRef} className="relative shrink-0">
      <motion.button
        ref={menu.triggerRef}
        type="button"
        whileTap={tapScale}
        onClick={menu.toggle}
        onKeyDown={menu.onKeyDown}
        onBlur={menu.onBlur}
        aria-expanded={menu.isOpen}
        aria-haspopup="menu"
        className={cn(
          "flex min-h-11 items-center gap-1.5 rounded-control border border-control bg-surface px-3 text-small font-semibold text-text transition-colors cursor-pointer select-none hover:bg-surface-subtle",
          menu.isOpen && "bg-surface-subtle",
        )}
      >
        <Settings2 className="size-4" aria-hidden="true" />
        <span>Manage club</span>
        <ChevronDown
          className={cn("size-4 text-muted transition-transform", menu.isOpen && "rotate-180")}
          aria-hidden="true"
        />
      </motion.button>

      <AnimatePresence>
        {menu.isOpen && (
          <motion.div
            ref={menu.menuRef}
            role="menu"
            aria-label="Manage club"
            onKeyDown={menu.onKeyDown}
            onBlur={menu.onBlur}
            initial={{ opacity: 0, scale: 0.96, y: -4 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={quickSpring}
            className="absolute right-0 top-full z-40 mt-2 w-52 origin-top-right rounded-card border border-border bg-surface-raised p-1.5 shadow-2"
          >
            {reportsHref && (
              <Link
                to={reportsHref}
                role="menuitem"
                onClick={menu.close}
                className={cn(ITEM, "text-text")}
              >
                <ChartNoAxesColumn className="size-4" aria-hidden="true" />
                Reports
              </Link>
            )}
            {canEdit && (
              <button
                type="button"
                role="menuitem"
                onClick={choose(onEdit)}
                className={cn(ITEM, "text-text")}
              >
                <Pencil className="size-4" aria-hidden="true" />
                Edit club
              </button>
            )}
            {canArchive && (
              <button
                type="button"
                role="menuitem"
                onClick={choose(onArchive)}
                className={cn(ITEM, "text-danger-text")}
              >
                <Archive className="size-4" aria-hidden="true" />
                Archive club
              </button>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
