import React, { useState } from "react";
import { useUpdateOrganization } from "../../hooks/useOrganizations";
import type { Organization } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Input } from "../common/Input";
import { Modal } from "../common/Modal";

export interface ClubEditModalProps {
  organization: Organization | null;
  isOpen: boolean;
  onClose: () => void;
}

/**
 * Officer tools modal for updating club profile tagline, description,
 * contact email, and external website.
 */
export const ClubEditModal: React.FC<ClubEditModalProps> = ({ organization, isOpen, onClose }) => {
  const [tagline, setTagline] = useState(organization?.tagline ?? "");
  const [description, setDescription] = useState(organization?.description ?? "");
  const [contactEmail, setContactEmail] = useState(organization?.contact_email ?? "");
  const [websiteUrl, setWebsiteUrl] = useState(organization?.website_url ?? "");

  // Sync state on opening
  React.useEffect(() => {
    if (organization) {
      setTagline(organization.tagline);
      setDescription(organization.description ?? "");
      setContactEmail(organization.contact_email ?? "");
      setWebsiteUrl(organization.website_url ?? "");
    }
  }, [organization]);

  const updateMutation = useUpdateOrganization();

  const handleSave = (e: React.FormEvent) => {
    e.preventDefault();
    if (!organization) return;
    updateMutation.mutate(
      {
        id: organization.id,
        data: {
          tagline,
          description,
          contact_email: contactEmail,
          website_url: websiteUrl,
        },
      },
      {
        onSuccess: () => {
          onClose();
        },
      },
    );
  };

  if (!organization) return null;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Edit club"
      subtitle={organization.name}
      maxWidth="lg"
    >
      <form onSubmit={handleSave} className="space-y-4">
        <FormField id="club-tagline" label="Tagline (Short Pitch)">
          {(a11y) => (
            <Input
              {...a11y}
              value={tagline}
              onChange={(e) => setTagline(e.target.value)}
              placeholder="One-line overview of the club"
              required
            />
          )}
        </FormField>

        <FormField id="club-description" label="Detailed Description">
          {(a11y) => (
            <textarea
              {...a11y}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={4}
              className={controlClassName}
              placeholder="Explain meetings, mission, projects, and activities..."
              required
            />
          )}
        </FormField>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormField id="club-contact-email" label="Officer Contact Email">
            {(a11y) => (
              <Input
                {...a11y}
                type="email"
                value={contactEmail}
                onChange={(e) => setContactEmail(e.target.value)}
                placeholder="club@campus.edu"
                required
              />
            )}
          </FormField>
          <FormField id="club-website" label="Official Website URL">
            {(a11y) => (
              <Input
                {...a11y}
                type="url"
                value={websiteUrl}
                onChange={(e) => setWebsiteUrl(e.target.value)}
                placeholder="https://..."
              />
            )}
          </FormField>
        </div>

        {updateMutation.isError && <Alert variant="danger">{updateMutation.error.message}</Alert>}

        <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" isLoading={updateMutation.isPending}>
            Save changes
          </Button>
        </div>
      </form>
    </Modal>
  );
};
