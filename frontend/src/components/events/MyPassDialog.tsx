/**
 * "My pass": the signed QR code an attendee shows an officer at the door. The token is loaded
 * only when the dialog opens and works until the event ends.
 */

import type React from "react";
import { useAttendeePass } from "../../hooks/useEvents";
import { ApiError } from "../../lib/api";
import { formatClockTime } from "../../lib/eventTime";
import type { CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";
import { QrCode } from "./QrCode";

/** Props for {@link MyPassDialog}. */
export interface MyPassDialogProps {
  /** The event the pass is for. */
  event: CampusEvent | null;
  /** Whether the dialog is open. */
  isOpen: boolean;
  /** Close handler. */
  onClose: () => void;
}

/**
 * Explains why a pass could not be loaded.
 *
 * @param error - The query error.
 * @returns A sentence the attendee can act on.
 */
function passErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 403) {
    return "You need an active registration to show a pass for this event.";
  }
  if (error instanceof ApiError && error.message) return error.message;
  return "Your pass could not be loaded. Try again in a moment.";
}

/**
 * Shows the attendee's pass for the event.
 *
 * @param props - The event, open state and close handler.
 * @returns The dialog, or null without an event.
 */
export const MyPassDialog: React.FC<MyPassDialogProps> = ({ event, isOpen, onClose }) => {
  const pass = useAttendeePass(event?.id, isOpen);
  if (!event) return null;

  return (
    <Modal isOpen={isOpen} onClose={onClose} title="My pass" subtitle={event.title} maxWidth="sm">
      {pass.isPending && !pass.isError && (
        <Skeleton className="mx-auto aspect-square w-full max-w-64" />
      )}
      {pass.isError && <Alert variant="danger">{passErrorMessage(pass.error)}</Alert>}
      {pass.data && (
        <div className="flex flex-col items-center gap-4 text-center">
          <QrCode
            value={pass.data.token}
            label="My check-in pass"
            className="block w-full max-w-64"
          />
          <p className="text-body text-text">
            Show this code to the event officer when you arrive.
          </p>
          <p className="text-small text-muted">
            Valid until the event ends at {formatClockTime(pass.data.expires_at, event.timezone)}.
          </p>
        </div>
      )}
    </Modal>
  );
};
