/**
 * Standalone Club Profile View for /clubs/:slug and /c/:contextId/clubs/:slug.
 */

import {
  AlertCircle,
  Archive,
  Check,
  Clock,
  Edit3,
  ExternalLink,
  Globe,
  Mail,
  MoveLeft,
  Plus,
  RotateCcw,
  UserMinus,
  Users,
  X,
} from "lucide-react";
import type React from "react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import {
  useArchiveOrganization,
  useJoinOrganization,
  useLeaveOrganization,
  useOrganization,
  useOrganizationMembers,
  useUpdateMemberStatus,
} from "../../hooks/useOrganizations";
import { organizationCategoryLabel } from "../../lib/labels";
import { pluralize } from "../../lib/utils";
import type { Organization, PublicMember } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Modal } from "../common/Modal";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";
import { ClubEditModal } from "./ClubEditModal";
import { CourseAttendancePanel } from "./CourseAttendancePanel";
import { CourseSpaceEvents, CourseSpaceMembership } from "./CourseSpaceSections";

/**
 * Safely extracts the display name from a member record, supporting both
 * MembershipSerializer (returned to officers/staff) and PublicMemberSerializer (returned to learners).
 *
 * @param member - Member object containing display_name or user.display_name.
 * @returns Non-empty display name string.
 */
function getMemberName(member: unknown): string {
  if (!member || typeof member !== "object") return "Member";
  const m = member as { user?: { display_name?: string }; display_name?: string };
  return m.user?.display_name || m.display_name || "Member";
}

/**
 * Safely extracts the user identifier from a member record.
 *
 * @param member - Member or membership object.
 * @returns UUID string or undefined.
 */
function getMemberUserId(member: PublicMember): string | undefined {
  return member.user_id || member.user?.id;
}

export const ClubProfileView: React.FC = () => {
  const { slug } = useParams<{ slug: string }>();
  const contextId = useCourseContext() ?? undefined;
  const navigate = useNavigate();
  const { user } = useAuth();

  const [editingOrg, setEditingOrg] = useState<Organization | null>(null);
  const [isArchiveModalOpen, setIsArchiveModalOpen] = useState(false);
  const [rosterTab, setRosterTab] = useState<"active" | "removed">("active");
  const [updatingMemberId, setUpdatingMemberId] = useState<string | null>(null);

  const { data: organization, isLoading, isError } = useOrganization(slug, contextId);

  const isStaff = Boolean(user?.is_staff);
  const isOfficer = Boolean(organization?.is_officer || organization?.can_manage || isStaff);
  const canManage = Boolean(organization?.can_manage || isOfficer);
  const isApprovalRequired = organization?.membership_policy === "approval";
  // Course spaces take their members from enrolment, so they never get a Join button.
  const isCourseSpace = organization?.kind === "course_space";
  // A course space's roster (names and user IDs) is for managers only. The API refuses others.
  const rosterVisible = Boolean(organization) && (!isCourseSpace || canManage);
  const { data: members, isLoading: isLoadingMembers } = useOrganizationMembers(
    rosterVisible ? slug : null,
  );

  // Fetch pending members if manager and membership policy requires approval
  const { data: pendingMembers, isLoading: isLoadingPending } = useOrganizationMembers(
    canManage && isApprovalRequired ? slug : null,
    "pending",
  );

  // Fetch removed members query when canManage is true so the counter reflects the real count
  const { data: removedMembers, isLoading: isLoadingRemoved } = useOrganizationMembers(
    canManage ? slug : null,
    "removed",
  );

  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();
  const archiveMutation = useArchiveOrganization();
  const updateMemberStatusMutation = useUpdateMemberStatus();

  const isMember = Boolean(organization?.is_member);
  const isPendingApproval = organization?.membership_status === "pending";
  const isPending = joinMutation.isPending || leaveMutation.isPending;

  const handleToggleMembership = () => {
    if (!organization || isPendingApproval) return;
    if (isMember) {
      leaveMutation.mutate(organization.id);
    } else {
      joinMutation.mutate(organization.id);
    }
  };

  const handleUpdateMember = (
    member: PublicMember,
    action: "approve" | "decline" | "remove" | "restore",
  ) => {
    if (!organization) return;
    setUpdatingMemberId(member.id);
    updateMemberStatusMutation.mutate(
      {
        orgId: organization.id,
        action,
        membershipId: member.id,
        userId: getMemberUserId(member),
      },
      {
        onSettled: () => setUpdatingMemberId(null),
      },
    );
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
          icon={<Users className="w-8 h-8 text-muted" />}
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

  const officers = members?.filter((m) => m.role === "officer") ?? [];
  const regularMembers = members?.filter((m) => m.role === "member") ?? [];

  return (
    <div className="space-y-6 max-w-4xl mx-auto">
      {/* Back Navigation */}
      <div>
        <Link
          to={backPath}
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-muted hover:text-text transition-colors"
        >
          <MoveLeft className="w-4 h-4" />
          <span>Back to Directory</span>
        </Link>
      </div>

      {/* Main Profile Card */}
      <div className="rounded-3xl bg-surface-raised border border-border shadow-md overflow-hidden">
        {/* Banner Cover Image */}
        <div className="relative h-52 sm:h-64 w-full bg-border overflow-hidden">
          {organization.cover_image_url ? (
            <img src={organization.cover_image_url} alt="" className="w-full h-full object-cover" />
          ) : (
            <div className="w-full h-full bg-primary" />
          )}
          <div className="absolute inset-0 bg-gradient-to-t from-scrim via-transparent to-transparent" />
        </div>

        <div className="px-6 sm:px-8 pb-8 pt-0 relative">
          {/* Floating Logo & Quick Actions */}
          <div className="flex items-end justify-between -mt-14 mb-5 flex-wrap gap-4">
            <div className="w-24 h-24 rounded-3xl overflow-hidden bg-surface-raised border-4 border-surface shadow-md">
              <OrganizationLogo
                name={organization.name}
                logoUrl={organization.logo_url}
                className="w-full h-full"
                textClassName="text-2xl"
              />
            </div>

            <div className="flex items-center gap-2.5 flex-wrap">
              {isStaff && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setIsArchiveModalOpen(true)}
                  className="gap-1.5 text-xs text-danger-text border-danger/30 hover:bg-danger-bg"
                  aria-label="Archive Club"
                >
                  <Archive className="w-3.5 h-3.5" />
                  <span>Archive Club</span>
                </Button>
              )}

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

              {!isCourseSpace && (
                <Button
                  size="sm"
                  variant={isMember ? "secondary" : isPendingApproval ? "outline" : "primary"}
                  isLoading={isPending}
                  disabled={isPendingApproval}
                  onClick={handleToggleMembership}
                  className="gap-1.5 text-xs"
                >
                  {isMember ? (
                    <>
                      <Check className="w-3.5 h-3.5 text-success-text" />
                      <span>Joined</span>
                    </>
                  ) : isPendingApproval ? (
                    <>
                      <Clock className="w-3.5 h-3.5 text-warning-text" />
                      <span>Request Pending</span>
                    </>
                  ) : (
                    <>
                      <Plus className="w-3.5 h-3.5" />
                      <span>Join Club</span>
                    </>
                  )}
                </Button>
              )}
            </div>
          </div>

          {/* Titles & Meta */}
          <div className="space-y-1.5">
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-2xl sm:text-3xl font-extrabold text-text tracking-tight">
                {organization.name}
              </h1>
              <Badge variant={organization.category}>
                {organizationCategoryLabel(organization.category)}
              </Badge>
              {isCourseSpace && <Badge variant="course_space">Course space</Badge>}
              {isOfficer && <Badge variant="officer">Officer Access</Badge>}
              {organization.status === "archived" && <StatusBadge status="archived" />}
            </div>
            <p className="text-sm sm:text-base font-medium text-muted">{organization.tagline}</p>
          </div>

          {/* Contact Links */}
          <div className="flex items-center gap-4 mt-4 text-xs text-muted flex-wrap">
            <div className="flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5" />
              <span>
                {organization.member_count}{" "}
                {pluralize(organization.member_count, "enrolled member")}
              </span>
            </div>
            {organization.contact_email && (
              <a
                href={`mailto:${organization.contact_email}`}
                className="flex items-center gap-1 hover:text-text transition-colors"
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
                className="flex items-center gap-1 hover:text-text transition-colors"
              >
                <Globe className="w-3.5 h-3.5" />
                <span>Website</span>
                <ExternalLink className="w-2.5 h-2.5 opacity-60" />
              </a>
            )}
          </div>

          {isCourseSpace && <CourseSpaceMembership organization={organization} />}

          {/* Description Body */}
          {organization.description && (
            <div className="mt-6 pt-6 border-t border-border">
              <h2 className="text-xs font-bold uppercase tracking-wider text-muted mb-2">
                About the Organization
              </h2>
              <p className="text-sm text-text leading-relaxed whitespace-pre-line">
                {organization.description}
              </p>
            </div>
          )}

          {isCourseSpace && <CourseSpaceEvents organization={organization} canCreate={canManage} />}

          {isCourseSpace && canManage && organization.course && (
            <CourseAttendancePanel course={organization.course} />
          )}

          {/* Pending Member Requests Section (Approval Required Policy) */}
          {canManage && isApprovalRequired && (
            <div className="mt-8 pt-6 border-t border-border">
              <div className="flex items-center justify-between mb-4">
                <div className="flex items-center gap-2">
                  <h2 className="text-xs font-bold uppercase tracking-wider text-warning-text">
                    Pending Member Requests
                  </h2>
                  {pendingMembers && pendingMembers.length > 0 && (
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-warning-bg text-warning-text border border-warning/30">
                      {pendingMembers.length}
                    </span>
                  )}
                </div>
              </div>

              {isLoadingPending ? (
                <div className="space-y-2">
                  <Skeleton className="w-full h-12 rounded-xl" />
                  <Skeleton className="w-full h-12 rounded-xl" />
                </div>
              ) : pendingMembers && pendingMembers.length > 0 ? (
                <div className="divide-y divide-border rounded-xl border border-border bg-surface-subtle overflow-hidden">
                  {pendingMembers.map((member) => {
                    const memberName = getMemberName(member);
                    const isUpdating =
                      updateMemberStatusMutation.isPending && updatingMemberId === member.id;
                    return (
                      <div
                        key={member.id}
                        className="p-3.5 flex items-center justify-between gap-3 flex-wrap hover:bg-surface-subtle transition-colors"
                      >
                        <div className="flex items-center gap-3 min-w-0">
                          <div className="w-8 h-8 rounded-full bg-warning-bg text-warning-text flex items-center justify-center font-bold text-xs flex-shrink-0">
                            {memberName.slice(0, 2).toUpperCase()}
                          </div>
                          <div className="min-w-0">
                            <p className="text-xs font-semibold text-text truncate">{memberName}</p>
                            <p className="text-[11px] text-muted">
                              Requested {new Date(member.created_at).toLocaleDateString()}
                            </p>
                          </div>
                        </div>

                        <div className="flex items-center gap-2">
                          <Button
                            size="sm"
                            variant="outline"
                            isLoading={isUpdating}
                            onClick={() => handleUpdateMember(member, "decline")}
                            className="text-xs gap-1 text-muted hover:text-danger-text"
                            aria-label={`Decline request from ${memberName}`}
                          >
                            <X className="w-3.5 h-3.5" />
                            <span>Decline</span>
                          </Button>
                          <Button
                            size="sm"
                            variant="primary"
                            isLoading={isUpdating}
                            onClick={() => handleUpdateMember(member, "approve")}
                            className="text-xs gap-1 bg-success hover:bg-success-text text-on-success"
                            aria-label={`Approve request from ${memberName}`}
                          >
                            <Check className="w-3.5 h-3.5" />
                            <span>Approve</span>
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-muted italic">No pending membership requests.</p>
              )}
            </div>
          )}

          {/* Member Roster Section: hidden from non-managers of a course space */}
          {rosterVisible && (
            <div className="mt-8 pt-6 border-t border-border">
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-xs font-bold uppercase tracking-wider text-muted">
                  Leadership & Officers
                </h2>
                <span className="text-xs text-muted">{officers.length} active</span>
              </div>

              {isLoadingMembers ? (
                <div className="space-y-2">
                  <Skeleton className="w-full h-10 rounded-xl" />
                  <Skeleton className="w-full h-10 rounded-xl" />
                </div>
              ) : officers.length > 0 ? (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 mb-6">
                  {officers.map((officer) => {
                    const officerName = getMemberName(officer);
                    return (
                      <div
                        key={officer.id}
                        className="flex items-center gap-3 p-3 rounded-xl bg-surface-subtle border border-border"
                      >
                        <div className="w-8 h-8 rounded-full bg-primary text-on-primary flex items-center justify-center font-bold text-xs">
                          {officerName.slice(0, 2).toUpperCase()}
                        </div>
                        <div className="min-w-0 flex-1">
                          <p className="text-xs font-semibold text-text truncate">{officerName}</p>
                          <p className="text-[11px] text-warning-text font-medium">
                            {officer.officer_title || "Officer"}
                          </p>
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-muted italic mb-6">No officers listed yet.</p>
              )}

              {/* Member Roster Header & Manager Tabs */}
              <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
                <div className="flex items-center gap-2">
                  <h2 className="text-xs font-bold uppercase tracking-wider text-muted">
                    Member Roster
                  </h2>
                  {canManage && (
                    <div className="inline-flex rounded-lg bg-surface-subtle p-0.5 text-xs">
                      <button
                        type="button"
                        onClick={() => setRosterTab("active")}
                        className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
                          rosterTab === "active"
                            ? "bg-surface-raised text-text shadow-xs"
                            : "text-muted hover:text-text"
                        }`}
                      >
                        Active ({regularMembers.length})
                      </button>
                      <button
                        type="button"
                        onClick={() => setRosterTab("removed")}
                        className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
                          rosterTab === "removed"
                            ? "bg-surface-raised text-text shadow-xs"
                            : "text-muted hover:text-text"
                        }`}
                      >
                        Removed ({removedMembers?.length ?? 0})
                      </button>
                    </div>
                  )}
                </div>
                {!canManage && (
                  <span className="text-xs text-muted">{regularMembers.length} enrolled</span>
                )}
              </div>

              {/* Active Members View */}
              {rosterTab === "active" &&
                (regularMembers.length > 0 ? (
                  <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
                    {regularMembers.map((member) => {
                      const memberName = getMemberName(member);
                      const isUpdating =
                        updateMemberStatusMutation.isPending && updatingMemberId === member.id;
                      return (
                        <div
                          key={member.id}
                          className="flex items-center justify-between gap-2 p-2 rounded-lg bg-surface-subtle border border-border text-xs text-text"
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <div className="w-5 h-5 rounded-full bg-border text-muted flex items-center justify-center font-medium text-[10px] flex-shrink-0">
                              {memberName.charAt(0).toUpperCase()}
                            </div>
                            <span className="truncate">{memberName}</span>
                          </div>

                          {canManage && (
                            <Button
                              size="sm"
                              variant="ghost"
                              isLoading={isUpdating}
                              onClick={() => handleUpdateMember(member, "remove")}
                              className="text-[11px] h-6 px-1.5 text-muted hover:text-danger-text hover:bg-danger-bg rounded"
                              aria-label={`Remove ${memberName}`}
                            >
                              <UserMinus className="w-3 h-3 mr-0.5" />
                              <span>Remove</span>
                            </Button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-xs text-muted italic">No active members enrolled.</p>
                ))}

              {/* Removed Members View (Officers/Managers) */}
              {canManage &&
                rosterTab === "removed" &&
                (isLoadingRemoved ? (
                  <div className="space-y-2">
                    <Skeleton className="w-full h-8 rounded-lg" />
                    <Skeleton className="w-full h-8 rounded-lg" />
                  </div>
                ) : removedMembers && removedMembers.length > 0 ? (
                  <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
                    {removedMembers.map((member) => {
                      const memberName = getMemberName(member);
                      const isUpdating =
                        updateMemberStatusMutation.isPending && updatingMemberId === member.id;
                      return (
                        <div
                          key={member.id}
                          className="flex items-center justify-between gap-2 p-2 rounded-lg bg-surface-subtle border border-border text-xs text-text opacity-75 hover:opacity-100 transition-opacity"
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <div className="w-5 h-5 rounded-full bg-border text-muted flex items-center justify-center font-medium text-[10px] flex-shrink-0">
                              {memberName.charAt(0).toUpperCase()}
                            </div>
                            <span className="truncate">{memberName}</span>
                          </div>

                          <Button
                            size="sm"
                            variant="outline"
                            isLoading={isUpdating}
                            onClick={() => handleUpdateMember(member, "restore")}
                            className="text-[11px] h-6 px-1.5 text-success-text border-success/30 hover:bg-success-bg rounded"
                            aria-label={`Restore ${memberName}`}
                          >
                            <RotateCcw className="w-3 h-3 mr-0.5" />
                            <span>Restore</span>
                          </Button>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-xs text-muted italic">No removed or inactive members.</p>
                ))}
            </div>
          )}
        </div>
      </div>

      {/* Officer Editing Modal */}
      <ClubEditModal
        organization={editingOrg}
        isOpen={Boolean(editingOrg)}
        onClose={() => setEditingOrg(null)}
      />

      {/* Archive Club Confirmation Modal */}
      <Modal
        isOpen={isArchiveModalOpen}
        onClose={() => {
          archiveMutation.reset();
          setIsArchiveModalOpen(false);
        }}
        title="Archive Organization"
        subtitle={organization.name}
        maxWidth="sm"
      >
        <div className="space-y-4">
          {archiveMutation.isError && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-danger-bg border border-danger/30 text-xs text-danger-text flex items-center gap-2"
            >
              <AlertCircle className="w-4 h-4 text-danger-text flex-shrink-0" />
              <span>{archiveMutation.error.message}</span>
            </div>
          )}
          <p className="text-xs text-muted leading-relaxed">
            Are you sure you want to archive <strong>{organization.name}</strong>? Archiving hides
            the club from the campus directory and prevents students from joining or creating
            events.
          </p>
          <div className="flex items-center justify-end gap-2 pt-2 border-t border-border">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                archiveMutation.reset();
                setIsArchiveModalOpen(false);
              }}
              className="text-xs"
            >
              Cancel
            </Button>
            <Button
              variant="primary"
              size="sm"
              isLoading={archiveMutation.isPending}
              onClick={() => {
                archiveMutation.mutate(organization.id, {
                  onSuccess: () => {
                    setIsArchiveModalOpen(false);
                    navigate(backPath);
                  },
                });
              }}
              className="text-xs bg-danger hover:bg-danger-hover text-on-danger"
            >
              Yes, Archive Club
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
};
