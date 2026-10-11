import { Shield, Sparkles, User, Users } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useAuth } from "../../hooks/useAuth";
import { fluidSpring, microTapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";

/**
 * Apple-style floating bottom pill for switching developer personas in 1-click.
 * Automatically hidden when running embedded inside an LMS iframe.
 */
export const DevPersonaSwitcher: React.FC = () => {
  const { persona, personas, switchPersona, isEmbedded } = useAuth();

  // If running inside LMS iframe, hide the floating dev bar
  if (isEmbedded) {
    return null;
  }

  const roleIcons = {
    student: <User className="w-3.5 h-3.5" />,
    officer: <Users className="w-3.5 h-3.5" />,
    admin: <Shield className="w-3.5 h-3.5" />,
  };

  return (
    <aside
      aria-label="Developer Persona Switcher"
      className="fixed bottom-5 left-1/2 -translate-x-1/2 z-40 max-w-[94vw]"
    >
      <div className="glass-pill rounded-full p-1.5 border border-stone-200/80 dark:border-stone-800 bg-white/90 dark:bg-stone-900/90 shadow-xl flex items-center gap-1.5 backdrop-blur-xl">
        <div className="flex items-center gap-1.5 px-3 py-1 text-stone-400 dark:text-stone-500 border-r border-stone-200 dark:border-stone-800">
          <Sparkles className="w-3.5 h-3.5 text-amber-500 animate-pulse" />
          <span className="text-[11px] font-semibold uppercase tracking-wider hidden sm:inline text-stone-600 dark:text-stone-400">
            Dev Persona
          </span>
        </div>

        <div className="flex items-center gap-1">
          {personas.map((p) => {
            const isSelected = p.id === persona.id;
            return (
              <motion.button
                key={p.id}
                type="button"
                whileTap={microTapScale}
                onClick={() => switchPersona(p.id)}
                className={cn(
                  "relative flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-semibold cursor-pointer select-none transition-colors",
                  isSelected
                    ? "text-stone-950 dark:text-stone-50"
                    : "text-stone-500 hover:text-stone-800 dark:text-stone-400 dark:hover:text-stone-200",
                )}
              >
                {isSelected && (
                  <motion.div
                    layoutId="activePersonaPill"
                    transition={fluidSpring}
                    className="absolute inset-0 bg-stone-100 dark:bg-stone-800 rounded-full border border-stone-300/80 dark:border-stone-700/80 shadow-xs"
                  />
                )}
                <span className="relative z-10 flex items-center gap-1.5">
                  <span
                    className={cn(
                      "p-0.5 rounded-full",
                      isSelected
                        ? "text-stone-900 dark:text-stone-100"
                        : "text-stone-400 dark:text-stone-500",
                    )}
                  >
                    {roleIcons[p.role]}
                  </span>
                  <span>{p.name.split(" ")[0]}</span>
                  <span className="text-[10px] opacity-70 font-normal hidden md:inline">
                    ({p.role})
                  </span>
                </span>
              </motion.button>
            );
          })}
        </div>
      </div>
    </aside>
  );
};
