/**
 * Confirmation dialog for ending an officer's seat. It says what the person loses and keeps.
 */

import type React from "react";
import { useEndOfficerSeat } from "../../hooks/useOfficerPositions";
import { requestErrorMessage } from "../../lib/api";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";

/** An officer's seat, as the dialog names it. */
export interface OfficerSeat {
  membershipId: string;
  /** The officer's name, or an empty string for an account without one. */
  name: string;
  /** The position or title, or an empty string for an officer without one. */
  title: string;
}

/** Props for {@link EndOfficerSeatModal}. */
export interface EndOfficerSeatModalProps {
  orgId: string;
  /** The seat to end, or null while the dialog is closed. */
  seat: OfficerSeat | null;
  onClose: () => void;
  /** Called with a sentence that says what changed, after the seat is ended. */
  onEnded: (message: string) => void;
}

/**
 * Asks before ending a seat. The officer stays a member, and the seat stays on their record.
 *
 * @param props - The club, the seat, and the callbacks.
 * @returns The dialog, or nothing while it is closed.
 */
export const EndOfficerSeatModal: React.FC<EndOfficerSeatModalProps> = ({
  orgId,
  seat,
  onClose,
  onEnded,
}) => {
  const endMutation = useEndOfficerSeat(orgId);
  const name = seat?.name || "This person";

  const close = (): void => {
    endMutation.reset();
    onClose();
  };

  return (
    <Modal
      isOpen={seat !== null}
      onClose={close}
      title="End this seat?"
      subtitle={[seat?.name, seat?.title].filter(Boolean).join(" · ") || undefined}
      maxWidth="sm"
    >
      <div className="space-y-4">
        {endMutation.isError && (
          <Alert variant="danger">
            {requestErrorMessage(endMutation.error, "The seat was not ended. Try again.")}
          </Alert>
        )}
        <p className="text-body text-text">
          {name} loses officer access now and stays a member. Their seat history is kept.
        </p>
        <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
          <Button variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button
            variant="danger"
            isLoading={endMutation.isPending}
            onClick={() => {
              if (!seat) return;
              endMutation.mutate(seat.membershipId, {
                onSuccess: () => {
                  onEnded(`${name} is no longer an officer.`);
                  close();
                },
              });
            }}
          >
            End seat
          </Button>
        </div>
      </div>
    </Modal>
  );
};
