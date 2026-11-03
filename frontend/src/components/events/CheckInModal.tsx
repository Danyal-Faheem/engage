import { CheckCircle2, Delete, KeyRound, Loader2 } from "lucide-react";
import { motion } from "motion/react";
import React, { useState } from "react";
import { useSelfCheckInMutation } from "../../hooks/useEvents";
import { CHECKIN_PIN_LENGTH } from "../../lib/checkin";
import { fluidSpring } from "../../lib/motion";
import type { CampusEvent } from "../../types";
import { Modal } from "../common/Modal";

export interface CheckInModalProps {
  event: CampusEvent | null;
  isOpen: boolean;
  onClose: () => void;
}

/**
 * Tactile iOS Passcode-inspired numeric PIN entry keypad (CHECKIN_PIN_LENGTH digits)
 * for student event attendance self-check-in.
 */
export const CheckInModal: React.FC<CheckInModalProps> = ({ event, isOpen, onClose }) => {
  const [pin, setPin] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const checkInMutation = useSelfCheckInMutation();

  // Reset state when modal is opened/closed
  React.useEffect(() => {
    if (isOpen) {
      setPin("");
      setErrorMsg(null);
      setSuccessMsg(null);
    }
  }, [isOpen]);

  if (!event) return null;

  const handleKeyPress = (digit: string) => {
    if (pin.length < CHECKIN_PIN_LENGTH) {
      const nextPin = pin + digit;
      setPin(nextPin);
      setErrorMsg(null);
      if (nextPin.length === CHECKIN_PIN_LENGTH) {
        submitPin(nextPin);
      }
    }
  };

  const handleBackspace = () => {
    setPin((prev) => prev.slice(0, -1));
    setErrorMsg(null);
  };

  const submitPin = (pinToSubmit: string) => {
    checkInMutation.mutate(
      { eventId: event.id, pin: pinToSubmit },
      {
        onSuccess: () => {
          setSuccessMsg("Successfully checked in! Attendance recorded.");
          setTimeout(() => {
            onClose();
          }, 1800);
        },
        onError: (err: Error) => {
          setErrorMsg(err.message || "Invalid PIN code. Please try again.");
          setPin("");
        },
      },
    );
  };

  const keypadKeys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "spacer", "0", "del"];

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Attendance Check-In"
      subtitle={event.title}
      maxWidth="sm"
    >
      <div className="flex flex-col items-center text-center">
        {/* Clean Key Icon */}
        <div className="w-12 h-12 rounded-control bg-surface-subtle text-text flex items-center justify-center mb-3 border border-border">
          <KeyRound className="w-5 h-5" />
        </div>
        <p className="text-xs text-muted max-w-xs mb-6 leading-relaxed">
          Enter the {CHECKIN_PIN_LENGTH}-digit PIN provided by event organizers in{" "}
          <strong className="text-text">{event.location}</strong>.
        </p>

        {/* High-Contrast Digit Display Boxes, one per PIN digit */}
        <div className="flex items-center gap-2 mb-6">
          {Array.from({ length: CHECKIN_PIN_LENGTH }, (_, index) => index).map((index) => {
            const digit = pin[index];
            const isCurrent = pin.length === index;
            return (
              <motion.div
                key={`digit-${index}`}
                animate={digit ? { scale: [1, 1.08, 1] } : {}}
                transition={fluidSpring}
                className={`w-11 h-14 rounded-control border flex items-center justify-center text-xl font-bold font-mono transition-colors ${
                  digit
                    ? "bg-primary text-on-primary border-primary shadow-xs"
                    : isCurrent
                      ? "bg-surface-raised border-primary ring-2 ring-border text-text"
                      : "bg-surface-subtle border-border text-muted"
                }`}
              >
                {digit ?? "•"}
              </motion.div>
            );
          })}
        </div>

        {/* Error or Success Alerts */}
        {errorMsg && (
          <motion.div
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            className="text-xs text-danger-text font-medium mb-4 px-3 py-1.5 rounded-lg bg-danger-bg border border-danger/30"
          >
            {errorMsg}
          </motion.div>
        )}

        {successMsg && (
          <motion.div
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            className="flex items-center gap-2 text-xs text-success-text font-semibold mb-4 px-3.5 py-2 rounded-xl bg-success-bg border border-success/30"
          >
            <CheckCircle2 className="w-4 h-4 text-success-text flex-shrink-0" />
            <span>{successMsg}</span>
          </motion.div>
        )}

        {/* iOS Passcode Tactile Keypad */}
        <div className="grid grid-cols-3 gap-3 w-full max-w-[260px] mb-4">
          {keypadKeys.map((key) => {
            if (key === "spacer") {
              return <div key="spacer" />;
            }
            if (key === "del") {
              return (
                <motion.button
                  key="del"
                  type="button"
                  whileTap={{ scale: 0.96 }}
                  onClick={handleBackspace}
                  disabled={checkInMutation.isPending}
                  aria-label="Delete last digit"
                  className="h-14 rounded-control bg-surface-subtle hover:bg-border flex items-center justify-center text-text font-medium transition-colors cursor-pointer select-none"
                >
                  <Delete className="w-5 h-5" />
                </motion.button>
              );
            }
            return (
              <motion.button
                key={key}
                type="button"
                whileTap={{ scale: 0.96 }}
                onClick={() => handleKeyPress(key)}
                disabled={checkInMutation.isPending}
                aria-label={key}
                className="h-14 rounded-control bg-surface-subtle hover:bg-border flex items-center justify-center text-text font-bold text-xl transition-colors cursor-pointer select-none"
              >
                {key}
              </motion.button>
            );
          })}
        </div>

        {checkInMutation.isPending && (
          <div className="flex items-center gap-2 text-xs text-muted mt-2">
            <Loader2 className="w-3.5 h-3.5 animate-spin text-muted" />
            <span>Verifying check-in...</span>
          </div>
        )}
      </div>
    </Modal>
  );
};
