import type React from "react";
import { useEffect, useRef, useState } from "react";
import { cn } from "../../lib/utils";

/** Props for {@link StickyActionBar}. */
export interface StickyActionBarProps {
  /** The one primary action (and at most one secondary), normally full-width `Button`s. */
  children: React.ReactNode;
  className?: string;
}

/**
 * Mobile bottom bar holding a page's one primary action (hidden from `md` up, where the action
 * sits in the page). Pads for the device safe area, reserves its own height in the flow so it
 * never covers the end of the page, and sets `scroll-padding-bottom` on the document so a
 * focused control is never hidden behind it (WCAG 2.4.11).
 *
 * @param props - Action content.
 * @returns A fixed bar plus a same-height spacer.
 */
export const StickyActionBar: React.FC<StickyActionBarProps> = ({ children, className }) => {
  const barRef = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(0);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar) return;
    const root = document.documentElement;
    const previous = root.style.scrollPaddingBottom;
    const measure = (): void => {
      // Hidden (md+) bars measure 0, which clears the padding.
      const next = bar.offsetHeight;
      setHeight(next);
      root.style.scrollPaddingBottom = next ? `${next}px` : previous;
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(bar);
    return () => {
      observer.disconnect();
      root.style.scrollPaddingBottom = previous;
    };
  }, []);

  return (
    <>
      <div aria-hidden="true" className="md:hidden" style={{ height }} />
      <div
        ref={barRef}
        className={cn(
          "fixed inset-x-0 bottom-0 z-30 border-t border-border bg-surface px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] md:hidden",
          className,
        )}
      >
        {children}
      </div>
    </>
  );
};
