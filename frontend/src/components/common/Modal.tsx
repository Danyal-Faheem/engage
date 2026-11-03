import { X } from "lucide-react";
import { AnimatePresence, motion, type PanInfo, useDragControls } from "motion/react";
import type React from "react";
import { useEffect, useId, useRef } from "react";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { modalDialogVariants, scrimVariants, sheetVariants } from "../../lib/motion";
import { cn } from "../../lib/utils";

/** Props for {@link Modal}. */
export interface ModalProps {
  isOpen: boolean;
  onClose: () => void;
  title?: React.ReactNode;
  subtitle?: React.ReactNode;
  children: React.ReactNode;
  maxWidth?: "sm" | "md" | "lg" | "xl" | "2xl";
  className?: string;
  /** Element to focus on open; defaults to the Close button. */
  initialFocusRef?: React.RefObject<HTMLElement | null>;
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Viewport width under which a modal becomes a bottom sheet. */
const SHEET_QUERY = "(max-width: 639px)";

/** Distance (px) or fling speed (px/s) past which a dragged sheet dismisses. */
const DISMISS_OFFSET = 96;
const DISMISS_VELOCITY = 500;

/**
 * Dialog with a solid scrim, a y-translate and fade on the fluid spring, a focus trap, Escape to
 * close and focus restoration. Under 640px it is a bottom sheet with a drag handle: drag it down
 * to dismiss, or use the always-visible Close button (the non-drag alternative, WCAG 2.5.7).
 *
 * Interruptible: enter and exit are springs, so closing or reopening mid-transition reverses
 * smoothly. The title id comes from `useId`, so several modals never collide.
 *
 * @param props - Open state, close handler, optional title and the body content.
 * @returns The dialog (or nothing while closed).
 */
export const Modal: React.FC<ModalProps> = ({
  isOpen,
  onClose,
  title,
  subtitle,
  children,
  maxWidth = "md",
  className,
  initialFocusRef,
}) => {
  const titleId = useId();
  const isSheet = useMediaQuery(SHEET_QUERY);
  const dragControls = useDragControls();
  const modalRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const previousActiveElementRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const initialFocusRefHolder = useRef(initialFocusRef);
  initialFocusRefHolder.current = initialFocusRef;

  useEffect(() => {
    if (isOpen) {
      // Save previously focused element before modal opened
      previousActiveElementRef.current = document.activeElement as HTMLElement | null;

      // Lock body scroll
      const originalOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";

      // Set initial focus to initialFocusRef if provided, otherwise close button or first focusable element
      const timer = requestAnimationFrame(() => {
        if (initialFocusRefHolder.current?.current) {
          initialFocusRefHolder.current.current.focus();
        } else if (closeButtonRef.current) {
          closeButtonRef.current.focus();
        } else if (modalRef.current) {
          const firstFocusable = modalRef.current.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
          firstFocusable?.focus();
        }
      });

      const handleKeyDown = (e: KeyboardEvent) => {
        if (e.key === "Escape") {
          onCloseRef.current();
          return;
        }

        if (e.key === "Tab") {
          if (!modalRef.current) return;
          const focusables = Array.from(
            modalRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
          ).filter((el) => el.offsetParent !== null || el.offsetWidth > 0 || el.offsetHeight > 0);

          if (focusables.length === 0) {
            e.preventDefault();
            return;
          }

          const firstElement = focusables[0];
          const lastElement = focusables[focusables.length - 1];

          if (e.shiftKey) {
            if (
              document.activeElement === firstElement ||
              !modalRef.current.contains(document.activeElement)
            ) {
              e.preventDefault();
              lastElement?.focus();
            }
          } else {
            if (
              document.activeElement === lastElement ||
              !modalRef.current.contains(document.activeElement)
            ) {
              e.preventDefault();
              firstElement?.focus();
            }
          }
        }
      };

      window.addEventListener("keydown", handleKeyDown);

      return () => {
        cancelAnimationFrame(timer);
        window.removeEventListener("keydown", handleKeyDown);
        document.body.style.overflow = originalOverflow;
        // Restore focus to previous active element
        if (previousActiveElementRef.current) {
          previousActiveElementRef.current.focus();
          previousActiveElementRef.current = null;
        }
      };
    }
  }, [isOpen]);

  const maxWidthStyles = {
    sm: "max-w-sm",
    md: "max-w-md",
    lg: "max-w-lg",
    xl: "max-w-xl",
    "2xl": "max-w-2xl",
  };

  const handleDragEnd = (_event: PointerEvent, info: PanInfo): void => {
    if (info.offset.y > DISMISS_OFFSET || info.velocity.y > DISMISS_VELOCITY) {
      onClose();
    }
  };

  const closeButton = (
    <button
      ref={closeButtonRef}
      type="button"
      onClick={onClose}
      aria-label="Close modal"
      className="flex size-9 pointer-coarse:size-(--control-height-touch) shrink-0 items-center justify-center rounded-control text-muted hover:bg-surface-subtle hover:text-text transition-colors"
    >
      <X className="size-5" aria-hidden="true" />
    </button>
  );

  return (
    <AnimatePresence>
      {isOpen && (
        <div
          className={cn(
            "fixed inset-0 z-50 flex justify-center overflow-y-auto",
            isSheet ? "items-end p-0" : "items-center p-4 sm:p-6",
          )}
        >
          {/* Solid scrim */}
          <motion.div
            variants={scrimVariants}
            initial="hidden"
            animate="visible"
            exit="exit"
            onClick={onClose}
            className="fixed inset-0 bg-scrim"
          />

          {/* Dialog, or bottom sheet under 640px */}
          <motion.div
            ref={modalRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={title ? titleId : undefined}
            variants={isSheet ? sheetVariants : modalDialogVariants}
            initial="hidden"
            animate="visible"
            exit="exit"
            {...(isSheet
              ? {
                  drag: "y" as const,
                  dragControls,
                  dragListener: false,
                  dragConstraints: { top: 0, bottom: 0 },
                  dragElastic: { top: 0, bottom: 0.6 },
                  onDragEnd: handleDragEnd,
                }
              : {})}
            className={cn(
              "relative z-10 flex w-full flex-col overflow-hidden border border-border bg-surface-raised shadow-3",
              isSheet
                ? "max-h-[92dvh] rounded-t-card rounded-b-none border-b-0 pb-[env(safe-area-inset-bottom)]"
                : "rounded-card",
              !isSheet && maxWidthStyles[maxWidth],
              className,
            )}
          >
            {isSheet && (
              <div
                aria-hidden="true"
                onPointerDown={(event) => dragControls.start(event)}
                className="flex h-6 shrink-0 cursor-grab touch-none justify-center pt-2"
              >
                <span className="h-1 w-10 rounded-full bg-border" />
              </div>
            )}

            {/* Header */}
            {(title || subtitle) && (
              <div
                className={cn(
                  "flex items-start justify-between gap-3 border-b border-border px-6 pb-3",
                  isSheet ? "pt-1" : "pt-5",
                )}
              >
                <div className="min-w-0">
                  {title && (
                    <h3 id={titleId} className="text-heading text-text">
                      {title}
                    </h3>
                  )}
                  {subtitle && <p className="mt-0.5 text-small text-muted">{subtitle}</p>}
                </div>
                {closeButton}
              </div>
            )}
            {!title && !subtitle && (
              <div className="absolute top-2 right-2 z-20 rounded-control bg-surface-raised">
                {closeButton}
              </div>
            )}

            {/* Body */}
            <div className="min-h-0 overflow-y-auto p-6 max-h-[80vh]">{children}</div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
};
