/**
 * Confirmation dialog for archiving a club. It states what archiving does before the staff
 * member commits.
 */

import type React from "react";
import { useArchiveOrganization } from "../../hooks/useOrganizations";
import type { Organization } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";

/** Props for {@link ClubArchiveModal}. */
export interface ClubArchiveModalProps {
  organization: Organization;
  isOpen: boolean;
  onClose: () => void;
  /** Called after the club is archived, for example to leave its profile page. */
  onArchived: () => void;
}

/**
 * Asks staff to confirm archiving. Archiving hides the club from the clubs list and stops
 * students joining it or scheduling events for it, as the service enforces.
 *
 * @param props - The club, open state and callbacks.
 * @returns The dialog.
 */
export const ClubArchiveModal: React.FC<ClubArchiveModalProps> = ({
  organization,
  isOpen,
  onClose,
  onArchived,
}) => {
  const archiveMutation = useArchiveOrganization();

  const close = () => {
    archiveMutation.reset();
    onClose();
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      title="Archive club"
      subtitle={organization.name}
      maxWidth="sm"
    >
      <div className="space-y-4">
        {archiveMutation.isError && <Alert variant="danger">{archiveMutation.error.message}</Alert>}
        <p className="text-body text-text">
          Archiving <strong>{organization.name}</strong> removes it from the clubs list. Students
          can no longer join it, and no new events can be scheduled for it.
        </p>
        <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
          <Button variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button
            variant="danger"
            isLoading={archiveMutation.isPending}
            onClick={() => archiveMutation.mutate(organization.id, { onSuccess: onArchived })}
          >
            Archive club
          </Button>
        </div>
      </div>
    </Modal>
  );
};
