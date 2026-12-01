/**
 * Full-screen check-in for officers: a large QR code that changes every 30 seconds and a countdown.
 * The six-digit PIN for people without a camera is hidden until the officer shows it, because a
 * photo of a screen that shows both would let someone check in later with the static PIN. It works
 * in a laptop or projector window and covers the app shell. The countdown only changes text and
 * ring length once a second, with no transitions, so reduced-motion settings need no extra
 * handling.
 */

import type React from "react";
import { useEffect, useId, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useCheckInDisplay, useEvent } from "../../hooks/useEvents";
import { useNow } from "../../hooks/useNow";
import { ApiError } from "../../lib/api";
import {
  buildCheckInUrl,
  countdownFraction,
  formatCheckInCode,
  secondsLeft,
} from "../../lib/checkinCode";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Skeleton } from "../common/Skeleton";
import { QrCode } from "./QrCode";

/** Radius of the countdown ring in its 36-unit viewBox. */
const RING_RADIUS = 14;

/**
 * Explains why the code could not be shown, in plain words.
 *
 * @param error - The query error.
 * @returns A sentence the officer can act on.
 */
function presentErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 403) {
    return "Only event officers can show the check-in code.";
  }
  if (error instanceof ApiError && error.message) return error.message;
  return "The check-in code could not be loaded. Try again in a moment.";
}

/**
 * A ring that empties over the 30-second window, drawn without transitions.
 *
 * @param props - Seconds left in the window.
 * @returns A decorative SVG; the seconds are also printed as text.
 */
const CountdownRing: React.FC<{ seconds: number }> = ({ seconds }) => {
  const circumference = 2 * Math.PI * RING_RADIUS;
  return (
    <svg aria-hidden="true" viewBox="0 0 36 36" className="size-10 shrink-0 -rotate-90">
      <circle
        cx="18"
        cy="18"
        r={RING_RADIUS}
        fill="none"
        strokeWidth="4"
        className="stroke-border"
      />
      <circle
        cx="18"
        cy="18"
        r={RING_RADIUS}
        fill="none"
        strokeWidth="4"
        strokeLinecap="round"
        strokeDasharray={circumference}
        strokeDashoffset={circumference * (1 - countdownFraction(seconds))}
        className="stroke-primary"
      />
    </svg>
  );
};

/**
 * The officer's presentation screen for one event.
 *
 * @returns The full-screen view; it fetches the current code and PIN itself.
 */
export const PresentCheckIn: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const contextId = useCourseContext() ?? undefined;
  const navigate = useNavigate();
  const titleId = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const { data: event } = useEvent(id, contextId);
  const display = useCheckInDisplay(id);
  const now = useNow(1000);
  const [isPinShown, setIsPinShown] = useState(false);

  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  const eventPath = `${contextId ? `/c/${contextId}` : ""}/events/${id ?? ""}`;
  const data = display.data;
  const left = data ? secondsLeft(data.seconds_remaining, display.dataUpdatedAt, now.getTime()) : 0;
  const checkInUrl = data && id ? buildCheckInUrl(window.location.origin, id, data.code) : "";

  return (
    <section
      aria-labelledby={titleId}
      className="fixed inset-0 z-50 flex flex-col overflow-y-auto bg-surface text-text"
    >
      <header className="flex items-center justify-between gap-4 border-b border-border px-4 py-3 sm:px-6">
        <div className="min-w-0">
          <p className="text-small text-muted">Present check-in</p>
          <h1
            id={titleId}
            ref={headingRef}
            tabIndex={-1}
            className="truncate text-heading text-text focus:outline-none"
          >
            {event?.title ?? "Event check-in"}
          </h1>
        </div>
        <Button variant="outline" onClick={() => navigate(eventPath)}>
          Close
        </Button>
      </header>

      <div className="flex flex-1 flex-col items-center justify-center gap-6 px-4 py-6 text-center">
        {display.isPending && !display.isError && (
          <Skeleton className="aspect-square w-[min(80vw,60vh)] max-w-full" />
        )}

        {display.isError && (
          <Alert variant="danger" className="max-w-md text-left">
            {presentErrorMessage(display.error)}
          </Alert>
        )}

        {data && (
          <>
            <p className="text-subheading text-text">Scan to check in</p>
            <div className="w-[min(80vw,60vh)] max-w-full">
              <QrCode value={checkInUrl} label="Check-in code" className="block h-auto w-full" />
            </div>
            <p className="font-mono text-[clamp(2rem,6vw,3.5rem)] font-semibold tracking-[0.15em] tabular-nums text-text">
              {formatCheckInCode(data.code)}
            </p>
            <div className="flex items-center gap-3 text-body text-muted">
              <CountdownRing seconds={left} />
              <p>
                Code changes in {left} {left === 1 ? "second" : "seconds"}
              </p>
            </div>

            <div className="w-full max-w-md border-t border-border pt-6">
              {isPinShown ? (
                <>
                  <p className="text-body text-muted">
                    No camera? Enter this PIN on the check-in page.
                  </p>
                  <p className="mt-2 font-mono text-[clamp(2rem,5vw,3rem)] font-semibold tracking-[0.2em] tabular-nums text-text">
                    {data.pin.slice(0, 3)} {data.pin.slice(3)}
                  </p>
                </>
              ) : (
                <p className="text-body text-muted">
                  Only for people without a camera. Show the PIN when they need it.
                </p>
              )}
              <Button
                variant="outline"
                className="mt-4"
                aria-expanded={isPinShown}
                onClick={() => setIsPinShown((shown) => !shown)}
              >
                {isPinShown ? "Hide PIN" : "Show PIN"}
              </Button>
            </div>
          </>
        )}
      </div>
    </section>
  );
};
