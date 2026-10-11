import { Calendar, Compass, Sparkles, UserCheck } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useAuth } from "../../hooks/useAuth";
import { fluidSpring, microTapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import { Badge } from "../common/Badge";

export type NavTab = "clubs" | "events" | "involvement";

export interface HeaderProps {
  activeTab: NavTab;
  onTabChange: (tab: NavTab) => void;
}

/**
 * Top navigation shell with frosted glass surface, tab navigation,
 * and active persona/LTI role context indicator.
 */
export const Header: React.FC<HeaderProps> = ({ activeTab, onTabChange }) => {
  const { user, persona } = useAuth();

  const tabs: { id: NavTab; label: string; icon: React.ReactNode }[] = [
    { id: "clubs", label: "Clubs Directory", icon: <Compass className="w-4 h-4" /> },
    { id: "events", label: "Campus Events", icon: <Calendar className="w-4 h-4" /> },
    { id: "involvement", label: "My Involvement", icon: <UserCheck className="w-4 h-4" /> },
  ];

  return (
    <header className="sticky top-0 z-30 w-full bg-white/80 dark:bg-stone-900/80 backdrop-blur-md border-b border-stone-200/60 dark:border-stone-800/60 transition-colors">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between gap-4">
        {/* Brand / Logo */}
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-tr from-stone-900 to-stone-700 dark:from-stone-100 dark:to-stone-300 flex items-center justify-center text-white dark:text-stone-900 shadow-xs">
            <Sparkles className="w-5 h-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-bold text-lg tracking-tight text-stone-900 dark:text-stone-50">
                Engage
              </span>
              <span className="text-[10px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded-md bg-stone-100 dark:bg-stone-800 text-stone-500 dark:text-stone-400">
                Campus
              </span>
            </div>
          </div>
        </div>

        {/* View Tabs */}
        <nav className="flex items-center gap-1 bg-stone-100/80 dark:bg-stone-800/60 p-1 rounded-xl border border-stone-200/50 dark:border-stone-700/50">
          {tabs.map((tab) => {
            const isActive = activeTab === tab.id;
            return (
              <motion.button
                key={tab.id}
                type="button"
                whileTap={microTapScale}
                onClick={() => onTabChange(tab.id)}
                className={cn(
                  "relative flex items-center gap-2 px-3.5 py-1.5 text-xs font-semibold rounded-lg transition-colors cursor-pointer select-none",
                  isActive
                    ? "text-stone-900 dark:text-stone-100"
                    : "text-stone-500 hover:text-stone-800 dark:text-stone-400 dark:hover:text-stone-200",
                )}
              >
                {isActive && (
                  <motion.div
                    layoutId="activeTabPill"
                    transition={fluidSpring}
                    className="absolute inset-0 bg-white dark:bg-stone-900 rounded-lg shadow-xs border border-stone-200/60 dark:border-stone-700/60"
                  />
                )}
                <span className="relative z-10 flex items-center gap-1.5">
                  {tab.icon}
                  <span className="hidden sm:inline">{tab.label}</span>
                </span>
              </motion.button>
            );
          })}
        </nav>

        {/* Active Role Indicator */}
        <div className="flex items-center gap-3">
          <div className="hidden md:flex flex-col items-end text-right">
            <div className="flex items-center gap-1.5">
              <span className="text-xs font-semibold text-stone-900 dark:text-stone-100">
                {user?.display_name ?? persona.name}
              </span>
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
                {persona.title}
              </Badge>
            </div>
            <span className="text-[11px] text-stone-400 dark:text-stone-500 font-mono">
              {persona.email}
            </span>
          </div>

          <div className="w-8 h-8 rounded-full bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center font-bold text-xs select-none shadow-xs">
            {persona.avatar}
          </div>
        </div>
      </div>
    </header>
  );
};
