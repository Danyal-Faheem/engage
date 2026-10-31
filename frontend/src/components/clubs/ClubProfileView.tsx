/**
 * Standalone Club Profile View for /clubs/:slug and /c/:contextId/clubs/:slug.
 */

import { Check, Edit3, ExternalLink, Globe, Mail, MoveLeft, Plus, Users } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import {
  useJoinOrganization,
  useLeaveOrganization,
  useOrganization,
  useOrganizationMembers,
} from "../../hooks/useOrganizations";
import type { Organization } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";
import { ClubEditModal } from "./ClubEditModal";

export const ClubProfileView: React.FC = () => {
  const { slug } = useParams<{ slug: string }>();
  const contextId = useCourseContext() ?? undefined;
  const [editingOrg, setEditingOrg] = useState<Organization | null>(null);

  const { data: organization, isLoading, isError } = useOrganization(slug, contextId);
  const { data: members, isLoading: isLoadingMembers } = useOrganizationMembers(slug);

  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();

  const isMember = Boolean(organization?.is_member);
  const isOfficer = Boolean(organization?.is_officer || organization?.can_manage);
  const isPending = joinMutation.isPending || leaveMutation.isPending;

  const handleToggleMembership = () => {
    if (!organization) return;
    if (isMember) {
      leaveMutation.mutate(organization.id);
    } else {
      joinMutation.mutate(organization.id);
    }
  };

  const backPath = contextId ? `/c/${contextId}` : "/";

  if (isLoading) {
    return (
      <div className="space-y-6 max-w-4xl mx-auto">
        <Skeleton className="w-32 h-8 rounded-lg" />
        <Skeleton className="w-full h-56 rounded-3xl" />
        <div className="space-y-4">
          <Skeleton className="w-1/2 h-8 rounded-lg" />
          <Skeleton className="w-3/4 h-5 rounded-md" />
          <Skeleton className="w-full h-32 rounded-2xl" />
        </div>
      </div>
    );
  }

  if (isError || !organization) {
    return (
      <div className="max-w-md mx-auto pt-12">
        <EmptyState
          icon={<Users className="w-8 h-8 text-stone-400" />}
          title="Club not found"
          description="The student organization you are looking for does not exist or may have been unlisted."
          action={
            <Link to={backPath}>
              <Button variant="primary" size="sm">
                <MoveLeft className="w-4 h-4 mr-1.5" />
                Return to Directory
              </Button>
            </Link>
          }
        />
      </div>
    );
  }

  const officers = members?.filter((m) => m.role === "officer" || m.role === "admin") ?? [];
  const regularMembers = members?.filter((m) => m.role === "member") ?? [];

  return (
    <div className="space-y-6 max-w-4xl mx-auto">
      {/* Back Navigation */}
      <div>
        <Link
          to={backPath}
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-stone-500 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-100 transition-colors"
        >
          <MoveLeft className="w-4 h-4" />
          <span>Back to Directory</span>
        </Link>
      </div>

      {/* Main Profile Card */}
      <div className="rounded-3xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 shadow-md overflow-hidden">
        {/* Banner Cover Image */}
        <div className="relative h-52 sm:h-64 w-full bg-stone-200 dark:bg-stone-800 overflow-hidden">
          {organization.cover_image_url ? (
            <img src={organization.cover_image_url} alt="" className="w-full h-full object-cover" />
          ) : (
            <div className="w-full h-full bg-stone-800 dark:bg-stone-900" />
          )}
          <div className="absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-transparent" />
        </div>

        <div className="px-6 sm:px-8 pb-8 pt-0 relative">
          {/* Floating Logo & Quick Actions */}
          <div className="flex items-end justify-between -mt-14 mb-5 flex-wrap gap-4">
            <div className="w-24 h-24 rounded-3xl overflow-hidden bg-white dark:bg-stone-900 border-4 border-white dark:border-stone-900 shadow-md">
              <img
                src={organization.logo_url}
                alt={organization.name}
                className="w-full h-full object-cover"
              />
            </div>

            <div className="flex items-center gap-2.5">
              {isOfficer && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setEditingOrg(organization)}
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

          {/* Titles & Meta */}
          <div className="space-y-1.5">
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
                {organization.name}
              </h1>
              <Badge variant={organization.category}>{organization.category}</Badge>
              {isOfficer && <Badge variant="officer">Officer Access</Badge>}
            </div>
            <p className="text-sm sm:text-base font-medium text-stone-600 dark:text-stone-300">
              {organization.tagline}
            </p>
          </div>

          {/* Contact Links */}
          <div className="flex items-center gap-4 mt-4 text-xs text-stone-500 dark:text-stone-400 flex-wrap">
            <div className="flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5" />
              <span>{organization.member_count} enrolled members</span>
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
                rel="noopener noreferrer"
                className="flex items-center gap-1 hover:text-stone-800 dark:hover:text-stone-200 transition-colors"
              >
                <Globe className="w-3.5 h-3.5" />
                <span>Website</span>
                <ExternalLink className="w-2.5 h-2.5 opacity-60" />
              </a>
            )}
          </div>

          {/* Description Body */}
          {organization.description && (
            <div className="mt-6 pt-6 border-t border-stone-100 dark:border-stone-800">
              <h2 className="text-xs font-bold uppercase tracking-wider text-stone-400 dark:text-stone-500 mb-2">
                About the Organization
              </h2>
              <p className="text-sm text-stone-700 dark:text-stone-300 leading-relaxed whitespace-pre-line">
                {organization.description}
              </p>
            </div>
          )}

          {/* Member Roster Section */}
          <div className="mt-8 pt-6 border-t border-stone-100 dark:border-stone-800">
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-xs font-bold uppercase tracking-wider text-stone-400 dark:text-stone-500">
                Leadership & Officers
              </h2>
              <span className="text-xs text-stone-400">{officers.length} active</span>
            </div>

            {isLoadingMembers ? (
              <div className="space-y-2">
                <Skeleton className="w-full h-10 rounded-xl" />
                <Skeleton className="w-full h-10 rounded-xl" />
              </div>
            ) : officers.length > 0 ? (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 mb-6">
                {officers.map((officer) => (
                  <div
                    key={officer.id}
                    className="flex items-center gap-3 p-3 rounded-xl bg-stone-50 dark:bg-stone-800/60 border border-stone-200/60 dark:border-stone-700/60"
                  >
                    <div className="w-8 h-8 rounded-full bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 flex items-center justify-center font-bold text-xs">
                      {officer.display_name.slice(0, 2).toUpperCase()}
                    </div>
                    <div className="min-w-0 flex-1">
                      <p className="text-xs font-semibold text-stone-900 dark:text-stone-100 truncate">
                        {officer.display_name}
                      </p>
                      <p className="text-[11px] text-amber-600 dark:text-amber-400 font-medium">
                        {officer.officer_title || "Officer"}
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-stone-400 italic mb-6">No officers listed yet.</p>
            )}

            {regularMembers.length > 0 && (
              <div>
                <div className="flex items-center justify-between mb-3">
                  <h2 className="text-xs font-bold uppercase tracking-wider text-stone-400 dark:text-stone-500">
                    Active Members
                  </h2>
                  <span className="text-xs text-stone-400">{regularMembers.length} enrolled</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                  {regularMembers.slice(0, 9).map((member) => (
                    <div
                      key={member.id}
                      className="flex items-center gap-2 p-2 rounded-lg bg-stone-50/50 dark:bg-stone-800/30 border border-stone-200/40 dark:border-stone-800 text-xs text-stone-700 dark:text-stone-300"
                    >
                      <div className="w-5 h-5 rounded-full bg-stone-200 dark:bg-stone-700 text-stone-600 dark:text-stone-300 flex items-center justify-center font-medium text-[10px]">
                        {member.display_name.charAt(0).toUpperCase()}
                      </div>
                      <span className="truncate">{member.display_name}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Officer Editing Modal */}
      <ClubEditModal
        organization={editingOrg}
        isOpen={Boolean(editingOrg)}
        onClose={() => setEditingOrg(null)}
      />
    </div>
  );
};
