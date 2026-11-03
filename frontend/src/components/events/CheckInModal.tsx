import { CheckCircle2, Delete } from "lucide-react";
import { motion } from "motion/react";
import React, { useId, useRef, useState } from "react";
import { useSelfCheckInMutation } from "../../hooks/useEvents";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { CHECKIN_PIN_LENGTH } from "../../lib/checkin";
import { fluidSpring, tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";

export interface CheckInModalProps {
  event: CampusEvent | null;
  isOpen: boolean;
  onClose: () => void;
}

/** What the service answers when the code is wrong or check-in is refused. */
const SERVER_REFUSED = "Invalid check-in PIN.";

const WRONG_CODE = "That code isn't right. Check it with the event officer and try again.";

const KEYPAD_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "spacer", "0", "del"];

/**
 * Check-in dialog (bottom sheet under 640px, modal above). The code goes into one real
 * `<input inputmode="numeric" autocomplete="one-time-code">`, so typing, paste, SMS autofill and
 * screen readers all work (WCAG 3.3.8). The six boxes only mirror it. A phone-style keypad shows
 * on touch devices only (`pointer: coarse`); desktop users type.
 *
 * @param props - The event to check in to, open state and close handler.
 * @returns The dialog, or null without an event.
 */
export const CheckInModal: React.FC<CheckInModalProps> = ({ event, isOpen, onClose }) => {
  const [pin, setPin] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [checkedIn, setCheckedIn] = useState(false);
  const [focused, setFocused] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const helperId = useId();
  const errorId = useId();
  const isTouch = useMediaQuery("(pointer: coarse)");

  const checkInMutation = useSelfCheckInMutation();
  const isPending = checkInMutation.isPending;

  // Reset state when the dialog opens.
  React.useEffect(() => {
    if (isOpen) {
      setPin("");
      setErrorMsg(null);
      setCheckedIn(false);
    }
  }, [isOpen]);

  if (!event) return null;

  const changePin = (next: string): void => {
    setPin(next.replace(/\D/g, "").slice(0, CHECKIN_PIN_LENGTH));
    setErrorMsg(null);
  };

  const submit = (e: React.FormEvent): void => {
    e.preventDefault();
    if (pin.length !== CHECKIN_PIN_LENGTH || isPending) return;
    checkInMutation.mutate(
      { eventId: event.id, pin },
      {
        onSuccess: () => setCheckedIn(true),
        onError: (err: Error) => {
          setErrorMsg(!err.message || err.message === SERVER_REFUSED ? WRONG_CODE : err.message);
          inputRef.current?.focus();
        },
      },
    );
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={`Check in to ${event.title}`}
      maxWidth="sm"
      // Touch devices get the keypad instead of the OS keyboard, so do not pop that up.
      initialFocusRef={isTouch ? undefined : inputRef}
    >
      {checkedIn ? (
        <div role="status" className="flex flex-col items-center gap-4 text-center">
          <CheckCircle2 className="size-10 text-success-text" aria-hidden="true" />
          <div>
            <p className="text-heading text-text">You're checked in.</p>
            <p className="mt-1 text-body text-muted">{event.title}</p>
          </div>
          <Button type="button" onClick={onClose} className="w-full">
            Done
          </Button>
        </div>
      ) : (
        <form onSubmit={submit} className="flex flex-col items-center gap-5">
          <p id={helperId} className="text-body text-muted text-center">
            Enter the {CHECKIN_PIN_LENGTH}-digit code the event officer shows.
          </p>

          {/* The real input sits over the boxes (invisible, 16px so iOS does not zoom). */}
          <div className="relative">
            <div className="flex items-center gap-2" aria-hidden="true">
              {Array.from({ length: CHECKIN_PIN_LENGTH }, (_, index) => index).map((index) => {
                const digit = pin[index];
                const isCurrent = focused && pin.length === index;
                return (
                  <motion.div
                    key={`digit-${index}`}
                    animate={digit ? { scale: [1, 1.08, 1] } : {}}
                    transition={fluidSpring}
                    className={cn(
                      "flex h-14 w-11 items-center justify-center rounded-control border bg-surface text-title font-semibold tabular-nums text-text",
                      errorMsg ? "border-danger" : "border-control",
                      isCurrent && "border-primary ring-2 ring-primary",
                    )}
                  >
                    {digit}
                  </motion.div>
                );
              })}
            </div>
            <input
              ref={inputRef}
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]*"
              maxLength={CHECKIN_PIN_LENGTH}
              aria-label="Check-in code"
              aria-describedby={errorMsg ? `${helperId} ${errorId}` : helperId}
              aria-invalid={errorMsg ? true : undefined}
              value={pin}
              readOnly={isPending}
              onChange={(e) => changePin(e.target.value)}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}
              className="absolute inset-0 size-full cursor-text bg-transparent text-[16px] text-transparent caret-transparent opacity-0"
            />
          </div>

          {errorMsg && (
            <Alert variant="danger" id={errorId} className="w-full">
              {errorMsg}
            </Alert>
          )}

          {isTouch && (
            <div className="grid w-full max-w-[16.5rem] grid-cols-3 gap-3">
              {KEYPAD_KEYS.map((key) => {
                if (key === "spacer") return <div key="spacer" />;
                const isDelete = key === "del";
                return (
                  <motion.button
                    key={key}
                    type="button"
                    whileTap={tapScale}
                    onClick={() => changePin(isDelete ? pin.slice(0, -1) : pin + key)}
                    disabled={isPending}
                    aria-label={isDelete ? "Delete last digit" : key}
                    className="flex h-14 cursor-pointer select-none items-center justify-center rounded-control bg-surface-subtle text-title font-semibold text-text transition-colors hover:bg-border disabled:opacity-50"
                  >
                    {isDelete ? <Delete className="size-6" aria-hidden="true" /> : key}
                  </motion.button>
                );
              })}
            </div>
          )}

          <div className="flex w-full gap-3 sm:justify-end">
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              className="flex-1 sm:flex-none"
            >
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={pin.length !== CHECKIN_PIN_LENGTH || isPending}
              className="flex-1 sm:flex-none"
            >
              {isPending ? "Checking in..." : "Check in"}
            </Button>
          </div>
        </form>
      )}
    </Modal>
  );
};
