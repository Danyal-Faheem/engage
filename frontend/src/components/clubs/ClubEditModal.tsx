import { Save } from "lucide-react";
import React, { useState } from "react";
import { useUpdateOrganization } from "../../hooks/useOrganizations";
import type { Organization } from "../../types";
import { Button } from "../common/Button";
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
      title="Edit Club Information"
      subtitle={`Officer Management Tool: ${organization.name}`}
      maxWidth="lg"
    >
      <form onSubmit={handleSave} className="space-y-4">
        <div>
          <label htmlFor="club-tagline" className="block text-xs font-semibold text-text mb-1.5">
            Tagline (Short Pitch)
          </label>
          <Input
            id="club-tagline"
            value={tagline}
            onChange={(e) => setTagline(e.target.value)}
            placeholder="One-line overview of the club"
            required
          />
        </div>

        <div>
          <label
            htmlFor="club-description"
            className="block text-xs font-semibold text-text mb-1.5"
          >
            Detailed Description
          </label>
          <textarea
            id="club-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={4}
            className="w-full bg-surface-subtle text-text placeholder:text-muted text-sm rounded-xl p-3 outline-none border border-transparent focus:border-control focus:bg-surface-raised resize-none transition-all"
            placeholder="Explain meetings, mission, projects, and activities..."
            required
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label
              htmlFor="club-contact-email"
              className="block text-xs font-semibold text-text mb-1.5"
            >
              Officer Contact Email
            </label>
            <Input
              id="club-contact-email"
              type="email"
              value={contactEmail}
              onChange={(e) => setContactEmail(e.target.value)}
              placeholder="club@campus.edu"
              required
            />
          </div>
          <div>
            <label htmlFor="club-website" className="block text-xs font-semibold text-text mb-1.5">
              Official Website URL
            </label>
            <Input
              id="club-website"
              type="url"
              value={websiteUrl}
              onChange={(e) => setWebsiteUrl(e.target.value)}
              placeholder="https://..."
            />
          </div>
        </div>

        <div className="mt-6 pt-4 border-t border-border flex items-center justify-end gap-2.5">
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            isLoading={updateMutation.isPending}
            className="gap-1.5"
          >
            <Save className="w-3.5 h-3.5" />
            <span>Save Changes</span>
          </Button>
        </div>
      </form>
    </Modal>
  );
};
