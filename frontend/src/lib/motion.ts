import type { Transition, Variants } from "motion/react";

/**
 * Apple Fluid Motion physics (docs/UI_REVAMP_PLAN.md section 8).
 *
 * Critically damped springs (damping ratio zeta = c / (2 * sqrt(k * m)) = 1.0) with a response
 * time T = 2 * pi / sqrt(k / m) between 0.35s and 0.40s, so nothing oscillates. These are the
 * only springs components may use. Motion answers a person's action; nothing animates by itself.
 */

/**
 * Spring for dialogs, sheets and structural changes: stiffness 273, damping 33, mass 1
 * (zeta 1.00, response 0.38s).
 */
export const fluidSpring: Transition = {
  type: "spring",
  stiffness: 273,
  damping: 33,
  mass: 1,
};

/**
 * Spring for menus and popovers: stiffness 322, damping 36, mass 1 (zeta 1.00, response 0.35s).
 */
export const quickSpring: Transition = {
  type: "spring",
  stiffness: 322,
  damping: 36,
  mass: 1,
};

/**
 * Zero-latency press scale response for high-craft touch/click feedback.
 */
export const tapScale = {
  scale: 0.97,
  transition: { duration: 0.08, ease: "easeOut" },
} as const;

/**
 * Micro-scale press response for subtle icon buttons and inline controls.
 */
export const microTapScale = {
  scale: 0.95,
  transition: { duration: 0.08, ease: "easeOut" },
} as const;

/**
 * Scrim fade for dialogs and sheets. A flat colour fade: no blur.
 */
export const scrimVariants: Variants = {
  hidden: { opacity: 0 },
  visible: { opacity: 1, transition: { duration: 0.2, ease: "easeOut" } },
  exit: { opacity: 0, transition: { duration: 0.15, ease: "easeIn" } },
};

/**
 * Centred dialog: rises 12px while fading in on the fluid spring. Exit uses the same spring so a
 * dialog reopened mid-exit reverses smoothly instead of restarting.
 */
export const modalDialogVariants: Variants = {
  hidden: { opacity: 0, y: 12 },
  visible: { opacity: 1, y: 0, transition: fluidSpring },
  exit: { opacity: 0, y: 12, transition: fluidSpring },
};

/**
 * Bottom sheet for narrow viewports: slides up from the bottom edge on the fluid spring.
 */
export const sheetVariants: Variants = {
  hidden: { y: "100%" },
  visible: { y: 0, transition: fluidSpring },
  exit: { y: "100%", transition: fluidSpring },
};
