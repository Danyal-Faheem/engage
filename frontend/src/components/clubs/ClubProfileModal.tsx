import { Check, Edit3, ExternalLink, Mail, Plus, Shield, Users } from "lucide-react";
import type React from "react";
import {
  useJoinOrganization,
  useLeaveOrganization,
  useOrganizationMembers,
} from "../../hooks/useOrganizations";
import { organizationCategoryLabel } from "../../lib/labels";
import { pluralize } from "../../lib/utils";
import type { Organization } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";

export interface ClubProfileModalProps {
  organization: Organization | null;
  isOpen: boolean;
  onClose: () => void;
  onOpenEdit: (org: Organization) => void;
}

/**
 * Detailed modal presentation for a student club, featuring leadership roster,
 * membership intake controls, and officer profile editing access.
 */
export const ClubProfileModal: React.FC<ClubProfileModalProps> = ({
  organization,
  isOpen,
  onClose,
  onOpenEdit,
}) => {
  // A course space's roster is for managers only. The API refuses anyone else, so do not ask.
  const rosterVisible = organization?.kind !== "course_space" || Boolean(organization?.can_manage);
  const { data: members, isLoading: isLoadingMembers } = useOrganizationMembers(
    rosterVisible ? (organization?.slug ?? null) : null,
  );
  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();

  if (!organization) return null;

  const isMember = Boolean(organization.is_member);
  const isOfficer = Boolean(organization.is_officer);
  const isPending = joinMutation.isPending || leaveMutation.isPending;

  const handleToggleMembership = () => {
    if (isMember) {
      leaveMutation.mutate(organization.id);
    } else {
      joinMutation.mutate(organization.id);
    }
  };

  const officers = members?.filter((m) => m.role === "officer") ?? [];
  const regularMembers = members?.filter((m) => m.role === "member") ?? [];

  return (
    <Modal isOpen={isOpen} onClose={onClose} maxWidth="xl" className="p-0">
      {/* Banner Cover Image */}
      <div className="relative h-44 w-full bg-stone-200 dark:bg-stone-800 overflow-hidden">
        {organization.cover_image_url ? (
          <img src={organization.cover_image_url} alt="" className="w-full h-full object-cover" />
        ) : (
          <div className="w-full h-full bg-stone-800 dark:bg-stone-900" />
        )}
        <div className="absolute inset-0 bg-gradient-to-t from-black/50 via-transparent to-transparent" />
      </div>

      <div className="px-6 pb-6 pt-0 relative">
        {/* Floating Logo & Quick Actions */}
        <div className="flex items-end justify-between -mt-12 mb-4">
          <div className="w-20 h-20 rounded-2xl overflow-hidden bg-white dark:bg-stone-900 border-2 border-white dark:border-stone-800 shadow-sm">
            <OrganizationLogo
              name={organization.name}
              logoUrl={organization.logo_url}
              className="w-full h-full"
              textClassName="text-lg"
            />
          </div>

          <div className="flex items-center gap-2">
            {isOfficer && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  onClose();
                  onOpenEdit(organization);
                }}
                className="gap-1.5 text-xs"
              >
                <Edit3 className="w-3.5 h-3.5" />
                <span>Edit Profile</span>
              </Button>
            )}

            <Button
              size="sm"
              variant={isMember ? "secondary" : "primary"}
              isLoading={isPending}
              onClick={handleToggleMembership}
              className="gap-1.5 text-xs"
            >
              {isMember ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                  <span>Joined</span>
                </>
              ) : (
                <>
                  <Plus className="w-3.5 h-3.5" />
                  <span>Join Club</span>
                </>
              )}
            </Button>
          </div>
        </div>

        {/* Club Titles & Meta */}
        <div className="space-y-1">
          <div className="flex items-center gap-2 flex-wrap">
            <h2 className="text-xl font-bold text-stone-900 dark:text-stone-100 tracking-tight">
              {organization.name}
            </h2>
            <Badge variant={organization.category}>
              {organizationCategoryLabel(organization.category)}
            </Badge>
            {isOfficer && <Badge variant="officer">Officer Access</Badge>}
          </div>
          <p className="text-sm font-medium text-stone-600 dark:text-stone-300">
            {organization.tagline}
          </p>
        </div>

        {/* Contact Links */}
        <div className="flex items-center gap-4 mt-3 text-xs text-stone-500 dark:text-stone-400 flex-wrap">
          <div className="flex items-center gap-1.5">
            <Users className="w-3.5 h-3.5" />
            <span>
              {organization.member_count} {pluralize(organization.member_count, "enrolled member")}
            </span>
          </div>
          {organization.contact_email && (
            <a
              href={`mailto:${organization.contact_email}`}
              className="flex items-center gap-1 hover:text-stone-800 dark:hover:text-stone-200 transition-colors"
            >
              <Mail className="w-3.5 h-3.5" />
              <span>{organization.contact_email}</span>
            </a>
          )}
          {organization.website_url && (
            <a
              href={organization.website_url}
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-1 hover:text-stone-800 dark:hover:text-stone-200 transition-colors"
            >
              <ExternalLink className="w-3.5 h-3.5" />
              <span>Official Site</span>
            </a>
          )}
        </div>

        {/* Description Body: natural title case */}
        <div className="mt-5 pt-5 border-t border-stone-100 dark:border-stone-800/80">
          <h3 className="text-xs font-semibold text-stone-900 dark:text-stone-100 mb-2">
            About this organization
          </h3>
          <p className="text-sm text-stone-700 dark:text-stone-300 leading-relaxed whitespace-pre-line">
            {organization.description}
          </p>
        </div>

        {/* Leadership & Members Roster: natural title case */}
        {rosterVisible && (
          <div className="mt-6 pt-5 border-t border-stone-100 dark:border-stone-800/80">
            <h3 className="text-xs font-semibold text-stone-900 dark:text-stone-100 mb-3 flex items-center gap-1.5">
              <Shield className="w-3.5 h-3.5 text-stone-500 dark:text-stone-400" />
              <span>Leadership & Officers</span>
            </h3>

            {isLoadingMembers ? (
              <div className="space-y-2">
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-10 w-full" />
              </div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                {officers.map((officer) => {
                  const name = officer.display_name || officer.user?.display_name || "Officer";
                  return (
                    <div
                      key={officer.id}
                      className="flex items-center gap-2.5 p-2.5 rounded-xl bg-stone-50 dark:bg-stone-800/50 border border-stone-200/60 dark:border-stone-700/60"
                    >
                      <div className="w-7 h-7 rounded-full bg-stone-200 dark:bg-stone-700 text-stone-800 dark:text-stone-200 flex items-center justify-center font-bold text-xs">
                        {name.charAt(0)}
                      </div>
                      <div>
                        <p className="text-xs font-semibold text-stone-900 dark:text-stone-100">
                          {name}
                        </p>
                        <p className="text-[11px] text-stone-500 dark:text-stone-400">
                          {officer.officer_title || "Club Officer"}
                        </p>
                      </div>
                    </div>
                  );
                })}

                {regularMembers.slice(0, 4).map((member) => {
                  const name = member.display_name || member.user?.display_name || "Member";
                  return (
                    <div
                      key={member.id}
                      className="flex items-center gap-2.5 p-2.5 rounded-xl bg-stone-50 dark:bg-stone-800/30 border border-stone-200/50 dark:border-stone-800"
                    >
                      <div className="w-7 h-7 rounded-full bg-stone-200 dark:bg-stone-700 text-stone-600 dark:text-stone-300 flex items-center justify-center font-medium text-xs">
                        {name.charAt(0)}
                      </div>
                      <div>
                        <p className="text-xs font-medium text-stone-800 dark:text-stone-200">
                          {name}
                        </p>
                        <p className="text-[10px] text-stone-500 dark:text-stone-400">
                          Active Member
                        </p>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
};
