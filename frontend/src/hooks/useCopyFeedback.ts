import { useCallback, useEffect, useRef, useState } from "react";
import { copyToClipboard } from "../lib/clipboard";

/** Return value of {@link useCopyFeedback}. */
export interface UseCopyFeedbackResult {
  /** True briefly after a successful clipboard copy. */
  copied: boolean;
  /** True briefly when a clipboard copy attempt fails. */
  copyFailed: boolean;
  /** Copies `text` to the clipboard and manages transient feedback state. */
  copy: (text: string) => Promise<boolean>;
  /** Clears any active feedback state and cancels pending timers. */
  reset: () => void;
}

/**
 * Manages transient copied / copy-failed UI feedback with timer cleanup on unmount.
 *
 * @param resetMs - Duration in milliseconds before `copied` resets (defaults to 2000ms).
 * @returns Feedback flags and `copy` / `reset` callbacks.
 */
export function useCopyFeedback(resetMs = 2000): UseCopyFeedbackResult {
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const isMountedRef = useRef(true);
  const timerRef = useRef<number | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const reset = useCallback(() => {
    clearTimer();
    setCopied(false);
    setCopyFailed(false);
  }, [clearTimer]);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      clearTimer();
    };
  }, [clearTimer]);

  const copy = useCallback(
    async (text: string): Promise<boolean> => {
      clearTimer();
      setCopyFailed(false);
      const ok = await copyToClipboard(text);
      if (!isMountedRef.current) return false;
      clearTimer();
      if (ok) {
        setCopied(true);
        timerRef.current = window.setTimeout(() => {
          timerRef.current = null;
          setCopied(false);
        }, resetMs);
        return true;
      }
      setCopied(false);
      setCopyFailed(true);
      timerRef.current = window.setTimeout(
        () => {
          timerRef.current = null;
          setCopyFailed(false);
        },
        Math.max(resetMs * 2, 4000),
      );
      return false;
    },
    [clearTimer, resetMs],
  );

  return { copied, copyFailed, copy, reset };
}
