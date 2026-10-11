import type { Transition, Variants } from "motion/react";

/**
 * Apple Fluid Motion physics configurations.
 *
 * Implements critically damped springs (damping ratio ζ = 1.0) with response
 * timing between 0.35s and 0.40s for fluid, responsive, non-oscillating animations
 * matching macOS and iOS system transitions.
 */

/**
 * Primary critically damped spring configuration for structural views and transitions.
 * Equivalent to Apple's standard smooth interactive spring.
 */
export const fluidSpring: Transition = {
  type: "spring",
  stiffness: 380,
  damping: 38,
  mass: 0.9,
};

/**
 * Snappy spring configuration for buttons, pills, and tactile controls.
 */
export const snappySpring: Transition = {
  type: "spring",
  stiffness: 500,
  damping: 45,
  mass: 0.8,
};

/**
 * Gentle spring for backdrop cards and ambient surfaces.
 */
export const gentleSpring: Transition = {
  type: "spring",
  stiffness: 280,
  damping: 32,
  mass: 1.0,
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
 * Apple-style hover lift animation for interactive cards.
 */
export const cardHover = {
  y: -3,
  scale: 1.01,
  transition: {
    type: "spring",
    stiffness: 400,
    damping: 32,
  },
} as const;

/**
 * Motion variants for modal backdrops with frosted glass blur.
 */
export const modalOverlayVariants: Variants = {
  hidden: {
    opacity: 0,
    backdropFilter: "blur(0px)",
  },
  visible: {
    opacity: 1,
    backdropFilter: "blur(12px)",
    transition: { duration: 0.22, ease: "easeOut" },
  },
  exit: {
    opacity: 0,
    backdropFilter: "blur(0px)",
    transition: { duration: 0.16, ease: "easeIn" },
  },
};

/**
 * Motion variants for modal dialog window with interruptible fluid spring scale.
 */
export const modalDialogVariants: Variants = {
  hidden: {
    opacity: 0,
    scale: 0.94,
    y: 12,
  },
  visible: {
    opacity: 1,
    scale: 1,
    y: 0,
    transition: fluidSpring,
  },
  exit: {
    opacity: 0,
    scale: 0.95,
    y: 8,
    transition: {
      duration: 0.16,
      ease: [0.32, 0, 0.67, 0],
    },
  },
};

/**
 * Sheet variants for slide-up drawers on mobile viewports.
 */
export const sheetVariants: Variants = {
  hidden: {
    y: "100%",
    opacity: 0.9,
  },
  visible: {
    y: 0,
    opacity: 1,
    transition: fluidSpring,
  },
  exit: {
    y: "100%",
    opacity: 0.9,
    transition: {
      duration: 0.22,
      ease: [0.32, 0, 0.67, 0],
    },
  },
};

/**
 * Staggered container variants for animating lists of cards or items.
 */
export const staggerContainer: Variants = {
  hidden: { opacity: 0 },
  visible: {
    opacity: 1,
    transition: {
      staggerChildren: 0.05,
      delayChildren: 0.02,
    },
  },
};

/**
 * Child item variant for staggered list reveals.
 */
export const staggerItem: Variants = {
  hidden: { opacity: 0, y: 10 },
  visible: {
    opacity: 1,
    y: 0,
    transition: fluidSpring,
  },
};
