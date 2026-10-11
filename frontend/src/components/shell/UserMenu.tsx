import { Check, ChevronDown, Shield, User, Users } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useAuth } from "../../hooks/useAuth";
import { fluidSpring, microTapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { DevPersona } from "../../types";
import { Badge } from "../common/Badge";

/**
 * Interactive Apple-style popover attached to the top-right user pill.
 *
 * Displays user avatar, name, email, and active campus role badge.
 * Outside LMS iframes, provides an Apple-style segmented picker to switch
 * between Student, Officer, and Admin personas with immediate reactive updates.
 */
export const UserMenu: React.FC = () => {
  const { user, persona, personas, switchPersona, isEmbedded } = useAuth();
  const [isOpen, setIsOpen] = useState(false);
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

  const roleIcons: Record<DevPersona["role"], React.ReactNode> = {
    student: <User className="w-3.5 h-3.5" />,
    officer: <Users className="w-3.5 h-3.5" />,
    admin: <Shield className="w-3.5 h-3.5" />,
  };

  const displayName = user?.display_name ?? persona.name;
  const displayEmail = user?.email ?? persona.email;

  const handleSelectPersona = (personaId: string) => {
    switchPersona(personaId);
    setIsOpen(false);
  };

  return (
    <div className="relative" ref={menuRef}>
      {/* Trigger Pill Button */}
      <motion.button
        type="button"
        whileTap={microTapScale}
        onClick={() => setIsOpen((prev) => !prev)}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        aria-label={`User menu for ${displayName}`}
        className={cn(
          "flex items-center gap-2.5 p-1 sm:px-2.5 sm:py-1.5 rounded-full border transition-all cursor-pointer select-none",
          isOpen
            ? "bg-stone-100 dark:bg-stone-800 border-stone-300 dark:border-stone-700 ring-2 ring-stone-900/10 dark:ring-stone-100/10"
            : "bg-white/80 dark:bg-stone-900/80 hover:bg-stone-100/90 dark:hover:bg-stone-800/90 border-stone-200/90 dark:border-stone-800",
        )}
      >
        {/* Avatar */}
        <div className="w-8 h-8 rounded-full bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center font-bold text-xs select-none shadow-xs">
          {persona.avatar}
        </div>

        {/* Name and Role text (hidden on small screens) */}
        <div className="hidden sm:flex flex-col items-start text-left leading-tight pr-0.5">
          <span className="text-xs font-semibold text-stone-900 dark:text-stone-100">
            {displayName}
          </span>
          <span className="text-[11px] text-stone-500 dark:text-stone-400 font-normal">
            {persona.title}
          </span>
        </div>

        <ChevronDown
          className={cn(
            "w-3.5 h-3.5 text-stone-400 transition-transform duration-200",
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
            <div className="flex items-center gap-3 p-2 rounded-xl bg-stone-50 dark:bg-stone-800/60 border border-stone-200/60 dark:border-stone-700/60">
              <div className="w-10 h-10 rounded-full bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center font-bold text-sm shadow-xs flex-shrink-0">
                {persona.avatar}
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <p className="text-xs font-bold text-stone-900 dark:text-stone-100 truncate">
                    {displayName}
                  </p>
                  <Badge
                    variant={
                      persona.role === "admin"
                        ? "admin"
                        : persona.role === "officer"
                          ? "officer"
                          : "default"
                    }
                    size="sm"
                  >
                    {persona.role}
                  </Badge>
                </div>
                <p className="text-[11px] text-stone-500 dark:text-stone-400 font-normal truncate mt-0.5">
                  {displayEmail}
                </p>
              </div>
            </div>

            {/* Persona Switcher Section (visible only when not in an LMS iframe) */}
            {!isEmbedded && (
              <div className="mt-3 pt-3 border-t border-stone-100 dark:border-stone-800">
                <div className="px-1.5 pb-2">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-stone-400 dark:text-stone-500">
                    Switch Persona (Dev Mode)
                  </span>
                </div>

                <div className="space-y-1">
                  {personas.map((p) => {
                    const isSelected = p.id === persona.id;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() => handleSelectPersona(p.id)}
                        className={cn(
                          "w-full flex items-center justify-between gap-2.5 px-2.5 py-2 rounded-xl text-left transition-colors cursor-pointer select-none",
                          isSelected
                            ? "bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 font-medium"
                            : "hover:bg-stone-100 dark:hover:bg-stone-800/80 text-stone-700 dark:text-stone-300",
                        )}
                      >
                        <div className="flex items-center gap-2.5 min-w-0">
                          <span
                            className={cn(
                              "p-1 rounded-lg flex-shrink-0",
                              isSelected
                                ? "bg-white/20 dark:bg-stone-900/10 text-white dark:text-stone-900"
                                : "bg-stone-100 dark:bg-stone-800 text-stone-500 dark:text-stone-400",
                            )}
                          >
                            {roleIcons[p.role]}
                          </span>
                          <div className="min-w-0">
                            <p className="text-xs font-semibold truncate leading-tight">{p.name}</p>
                            <p
                              className={cn(
                                "text-[11px] truncate leading-tight mt-0.5",
                                isSelected
                                  ? "text-stone-300 dark:text-stone-600"
                                  : "text-stone-400 dark:text-stone-500",
                              )}
                            >
                              {p.title}
                            </p>
                          </div>
                        </div>

                        {isSelected && (
                          <Check className="w-4 h-4 text-emerald-400 dark:text-emerald-600 flex-shrink-0" />
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
