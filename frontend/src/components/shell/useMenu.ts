import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";

/** Open state, refs and handlers returned by {@link useMenu}. */
export interface MenuBehavior {
  isOpen: boolean;
  close: () => void;
  toggle: () => void;
  /** Wrapper that contains both trigger and panel; used for outside-press and blur handling. */
  containerRef: React.RefObject<HTMLDivElement | null>;
  triggerRef: React.RefObject<HTMLButtonElement | null>;
  /** Attach to the element that holds the `role="menuitem"` children. */
  menuRef: React.RefObject<HTMLDivElement | null>;
  /** Attach to the trigger and the panel. */
  onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => void;
  /** Attach to the trigger and the panel. */
  onBlur: (event: React.FocusEvent<HTMLElement>) => void;
}

/**
 * Keyboard and focus behaviour shared by the header dropdown menus.
 *
 * Opening moves focus to the first `menuitem`; Arrow Up/Down, Home and End move between items
 * (wrapping); Escape closes and returns focus to the trigger; a press outside, focus leaving the
 * whole dropdown, or a route change closes it; ArrowDown on the closed trigger opens it.
 *
 * @returns Open state, refs and handlers to wire onto the trigger and the menu panel.
 */
export function useMenu(): MenuBehavior {
  const location = useLocation();
  const [isOpen, setIsOpen] = useState(false);
  // Closing on navigation during render (rather than in an effect) keeps the menu from staying
  // open after browser back or forward.
  const [menuPath, setMenuPath] = useState(location.pathname);
  if (menuPath !== location.pathname) {
    setMenuPath(location.pathname);
    setIsOpen(false);
  }

  const containerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [isOpen]);

  // Move focus into the menu when it opens so keyboard users start on the first item.
  useEffect(() => {
    if (isOpen) {
      menuRef.current?.querySelector<HTMLElement>("[role='menuitem']")?.focus();
    }
  }, [isOpen]);

  const close = () => setIsOpen(false);

  const onKeyDown = (event: React.KeyboardEvent<HTMLElement>): void => {
    if (event.key === "Escape") {
      if (isOpen) {
        event.stopPropagation();
        close();
        triggerRef.current?.focus();
      }
      return;
    }
    if (!isOpen && event.target === triggerRef.current && event.key === "ArrowDown") {
      event.preventDefault();
      setIsOpen(true);
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLElement>("[role='menuitem']") ?? [],
    );
    if (items.length === 0) return;
    event.preventDefault();
    const current = items.indexOf(document.activeElement as HTMLElement);
    let next: number;
    if (event.key === "Home") next = 0;
    else if (event.key === "End") next = items.length - 1;
    else next = (current + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    items[next]?.focus();
  };

  // Focus leaving the whole dropdown (Tab past the last item, for example) closes it.
  const onBlur = (event: React.FocusEvent<HTMLElement>): void => {
    if (!containerRef.current?.contains(event.relatedTarget as Node | null)) {
      close();
    }
  };

  return {
    isOpen,
    close,
    toggle: () => setIsOpen((prev) => !prev),
    containerRef,
    triggerRef,
    menuRef,
    onKeyDown,
    onBlur,
  };
}
