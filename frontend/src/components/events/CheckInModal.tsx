import { CheckCircle2, Delete, KeyRound, Loader2 } from "lucide-react";
import { motion } from "motion/react";
import React, { useState } from "react";
import { useSelfCheckInMutation } from "../../hooks/useEvents";
import { fluidSpring, microTapScale } from "../../lib/motion";
import type { CampusEvent } from "../../types";
import { Modal } from "../common/Modal";

export interface CheckInModalProps {
  event: CampusEvent | null;
  isOpen: boolean;
  onClose: () => void;
}

/**
 * Tactile 4-digit numeric PIN entry keypad for student event attendance self-check-in.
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
    if (pin.length < 4) {
      const nextPin = pin + digit;
      setPin(nextPin);
      setErrorMsg(null);
      if (nextPin.length === 4) {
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
        onSuccess: (data) => {
          setSuccessMsg(data.message);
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
        {/* Event Meta Summary */}
        <div className="w-12 h-12 rounded-2xl bg-amber-500/10 dark:bg-amber-500/20 text-amber-600 dark:text-amber-400 flex items-center justify-center mb-3">
          <KeyRound className="w-6 h-6" />
        </div>
        <p className="text-xs text-stone-500 dark:text-stone-400 max-w-xs mb-6">
          Enter the 4-digit PIN displayed by the event organizers in{" "}
          <strong className="text-stone-700 dark:text-stone-300">{event.location}</strong>.
        </p>

        {/* 4-Digit Display Boxes */}
        <div className="flex items-center gap-3 mb-6">
          {[0, 1, 2, 3].map((index) => {
            const digit = pin[index];
            const isCurrent = pin.length === index;
            return (
              <motion.div
                key={`digit-${index}`}
                animate={digit ? { scale: [1, 1.08, 1] } : {}}
                transition={fluidSpring}
                className={`w-12 h-14 rounded-xl border flex items-center justify-center text-xl font-bold font-mono transition-colors ${
                  digit
                    ? "bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 border-stone-900 dark:border-stone-100 shadow-xs"
                    : isCurrent
                      ? "bg-white dark:bg-stone-900 border-amber-500 ring-2 ring-amber-500/20 text-stone-900 dark:text-stone-100"
                      : "bg-stone-100/70 dark:bg-stone-800/70 border-stone-200 dark:border-stone-700 text-stone-400"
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
            className="text-xs text-red-600 dark:text-red-400 font-medium mb-4 px-3 py-1.5 rounded-lg bg-red-50 dark:bg-red-950/60 border border-red-200/50 dark:border-red-800/50"
          >
            {errorMsg}
          </motion.div>
        )}

        {successMsg && (
          <motion.div
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            className="flex items-center gap-2 text-xs text-emerald-700 dark:text-emerald-300 font-semibold mb-4 px-3 py-2 rounded-xl bg-emerald-50 dark:bg-emerald-950/60 border border-emerald-200/50"
          >
            <CheckCircle2 className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
            <span>{successMsg}</span>
          </motion.div>
        )}

        {/* Tactile Keypad */}
        <div className="grid grid-cols-3 gap-2.5 w-full max-w-[260px] mb-4">
          {keypadKeys.map((key) => {
            if (key === "spacer") {
              return <div key="spacer" />;
            }
            if (key === "del") {
              return (
                <motion.button
                  key="del"
                  type="button"
                  whileTap={microTapScale}
                  onClick={handleBackspace}
                  disabled={checkInMutation.isPending}
                  className="h-12 rounded-xl bg-stone-100 hover:bg-stone-200 dark:bg-stone-800 dark:hover:bg-stone-700 flex items-center justify-center text-stone-700 dark:text-stone-300 font-medium transition-colors cursor-pointer select-none"
                >
                  <Delete className="w-4 h-4" />
                </motion.button>
              );
            }
            return (
              <motion.button
                key={key}
                type="button"
                whileTap={microTapScale}
                onClick={() => handleKeyPress(key)}
                disabled={checkInMutation.isPending}
                className="h-12 rounded-xl bg-stone-100 hover:bg-stone-200 dark:bg-stone-800 dark:hover:bg-stone-700 flex items-center justify-center text-stone-900 dark:text-stone-100 font-bold text-lg font-mono transition-colors cursor-pointer select-none"
              >
                {key}
              </motion.button>
            );
          })}
        </div>

        {checkInMutation.isPending && (
          <div className="flex items-center gap-2 text-xs text-stone-500 mt-2">
            <Loader2 className="w-3.5 h-3.5 animate-spin text-amber-500" />
            <span>Verifying check-in...</span>
          </div>
        )}
      </div>
    </Modal>
  );
};
