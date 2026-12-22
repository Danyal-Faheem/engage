/**
 * Standalone Club Profile View for /clubs/:slug and /c/:contextId/clubs/:slug.
 *
 * A compact header (logo, name, "Category · N members", one status or primary action) sits above
 * tabs: Overview and Events for everyone, Members and Requests for officers. Officer actions live
 * in one "Manage club" menu.
 */

import { Clock, Users } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import {
  useFollowOrganization,
  useJoinOrganization,
  useLeaveOrganization,
  useOrganization,
  useOrganizationMembers,
  useReactivateOrganization,
  useUpdateMemberStatus,
} from "../../hooks/useOrganizations";
import { ApiError } from "../../lib/api";
import { organizationCategoryLabel } from "../../lib/labels";
import { pluralize } from "../../lib/utils";
import type { Organization, PublicMember } from "../../types";
import { Button } from "../common/Button";
import { CourseAccess } from "../common/CourseAccess";
import { CoverImage } from "../common/CoverImage";
import { EmptyState } from "../common/EmptyState";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";
import { type TabItem, Tabs, tabPanelProps } from "../common/Tabs";
import { ReportContentModal } from "../moderation/ReportContentModal";
import { Breadcrumbs } from "../shell/Breadcrumbs";
import { ClubActivityPanel } from "./ClubActivityPanel";
import { ClubArchiveModal } from "./ClubArchiveModal";
import { ClubEditModal } from "./ClubEditModal";
import { ClubManageMenu } from "./ClubManageMenu";
import { ClubMembersPanel } from "./ClubMembersPanel";
import { ClubOverview } from "./ClubOverview";
import { ClubRenewalBanner } from "./ClubRenewalBanner";
import { ClubRequestsPanel } from "./ClubRequestsPanel";
import { ClubSetupChecklist } from "./ClubSetupChecklist";
import { ClubUpdates } from "./ClubUpdates";
import { CourseAttendancePanel } from "./CourseAttendancePanel";
import { CourseSpaceEvents } from "./CourseSpaceSections";
import { getMemberUserId } from "./memberName";
import { OfficerPositionsPanel } from "./OfficerPositionsPanel";

type ClubTab = "overview" | "events" | "members" | "requests";

export const ClubProfileView: React.FC = () => {
  const { slug } = useParams<{ slug: string }>();
  const contextId = useCourseContext() ?? undefined;
  const navigate = useNavigate();
  const { user } = useAuth();

  const [editingOrg, setEditingOrg] = useState<Organization | null>(null);
  const [isArchiveModalOpen, setIsArchiveModalOpen] = useState(false);
  const [searchParams] = useSearchParams();
  // A link can open one tab, such as ?tab=events. A tab the viewer does not have shows Overview.
  const [selectedTab, setSelectedTab] = useState(
    (searchParams.get("tab") ?? "overview") as ClubTab,
  );
  const [isReportOpen, setIsReportOpen] = useState(false);
  const [updatingMemberId, setUpdatingMemberId] = useState<string | null>(null);
  const [nominee, setNominee] = useState<PublicMember | null>(null);

  const { data: organization, isLoading, isError, error } = useOrganization(slug, contextId);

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
  const { data: pendingMembers, isLoading: isLoadingPending } = useOrganizationMembers(
    canManage && isApprovalRequired ? slug : null,
    "pending",
  );
  // Fetched for managers so the Removed count is real.
  const { data: removedMembers, isLoading: isLoadingRemoved } = useOrganizationMembers(
    canManage ? slug : null,
    "removed",
  );

  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();
  const followMutation = useFollowOrganization();
  const reactivateMutation = useReactivateOrganization();
  const updateMemberStatusMutation = useUpdateMemberStatus();

  const isMember = Boolean(organization?.is_member);
  const isPendingApproval = organization?.membership_status === "pending";
  const contextPath = contextId ? `/c/${contextId}` : "";
  const backPath = contextPath || "/";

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
      { onSettled: () => setUpdatingMemberId(null) },
    );
  };

  if (isLoading) {
    return (
      <div role="status" aria-busy="true" className="mx-auto max-w-4xl space-y-6">
        <span className="sr-only">Loading club</span>
        <Skeleton className="h-6 w-40" />
        <div className="flex items-center gap-4">
          <Skeleton className="size-12" />
          <div className="flex-1 space-y-2">
            <Skeleton className="h-7 w-1/2" />
            <Skeleton className="h-5 w-1/3" />
          </div>
        </div>
        <Skeleton className="h-11 w-full" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }

  if (isError || !organization) {
    const notFound = (
      <div className="mx-auto max-w-md pt-12">
        <EmptyState
          icon={<Users aria-hidden="true" />}
          title="Club not found"
          description="This club does not exist, or it is no longer listed."
          action={
            <Link to={backPath}>
              <Button variant="primary">Back to clubs</Button>
            </Link>
          }
        />
      </div>
    );
    // Only a 404 can mean that the student is not in the course yet.
    const isMissing = error instanceof ApiError && error.status === 404;
    return isMissing ? <CourseAccess fallback={notFound} /> : notFound;
  }

  const officers = members?.filter((m) => m.role === "officer") ?? [];
  const regularMembers = members?.filter((m) => m.role === "member") ?? [];

  const tabs: TabItem[] = [
    { id: "overview", label: "Overview" },
    { id: "events", label: "Events" },
    ...(canManage && rosterVisible ? [{ id: "members", label: "Members" }] : []),
    ...(canManage && isApprovalRequired
      ? [
          {
            id: "requests",
            label: `Requests${pendingMembers && pendingMembers.length > 0 ? ` (${pendingMembers.length})` : ""}`,
          },
        ]
      : []),
  ];
  const activeTab = tabs.some((tab) => tab.id === selectedTab) ? selectedTab : "overview";

  const kindLabel = isCourseSpace
    ? organization.site_group
      ? "Cohort"
      : "Course space"
    : organizationCategoryLabel(organization.category);
  // Only an active club takes new members or followers. An inactive or archived one is read-only.
  const isOpenClub = organization.status === "active";
  const canJoin = !isCourseSpace && !isMember && !isPendingApproval && isOpenClub;
  // Following is for students who are not members. A course space has no follow.
  const canFollow = !isCourseSpace && !isMember && isOpenClub;
  const isFollowing = Boolean(organization.is_following);
  // A course space takes its members and their roles from enrolment, so it has no seats to fill.
  const canAppoint = Boolean(organization.can_appoint_officers) && !isCourseSpace;

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <Breadcrumbs items={[{ label: "Clubs", to: backPath }, { label: organization.name }]} />

      <CoverImage
        src={organization.cover_image_url}
        alt={organization.cover_alt_text ?? ""}
        toneKey={organization.name}
        loading="eager"
        className="aspect-[16/5] w-full rounded-control border border-border"
        fallbackClassName="h-24 w-full rounded-control border border-border sm:h-32"
      />

      <header className="space-y-3">
        <div className="flex flex-wrap items-start gap-x-4 gap-y-3">
          <OrganizationLogo
            name={organization.name}
            logoUrl={organization.logo_url}
            decorative
            className="size-12 shrink-0 rounded-control border border-border"
            textClassName="text-body"
          />
          <div className="min-w-0 flex-1 basis-48">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <h1 className="text-title text-text">{organization.name}</h1>
              {organization.status === "archived" && <StatusBadge status="archived" />}
              {organization.status === "inactive" && <StatusBadge status="inactive" />}
            </div>
            <p className="text-body text-muted">
              {kindLabel} · {organization.member_count}{" "}
              {pluralize(organization.member_count, "member")}
            </p>
          </div>
          <div className="ml-auto">
            <ClubManageMenu
              canEdit={isOfficer}
              canArchive={isStaff}
              reportsHref={
                isOfficer ? `${contextPath}/clubs/${organization.slug}/reports` : undefined
              }
              onEdit={() => setEditingOrg(organization)}
              onArchive={() => setIsArchiveModalOpen(true)}
            />
          </div>
        </div>

        {organization.tagline && <p className="text-body text-text">{organization.tagline}</p>}
        {organization.meeting_info && (
          <p className="flex items-center gap-2 text-body text-text">
            <Clock className="size-4 shrink-0 text-muted" aria-hidden="true" />
            {organization.meeting_info}
          </p>
        )}

        {/* The wrapper stays mounted so the label that replaces Join is announced. */}
        <div aria-live="polite" className="flex flex-wrap items-center gap-x-4 gap-y-2">
          {canJoin && (
            <Button
              size="lg"
              isLoading={joinMutation.isPending}
              onClick={() => joinMutation.mutate(organization.id)}
              className="w-full sm:w-auto"
            >
              Join club
            </Button>
          )}
          {isStaff && organization.status === "inactive" && (
            <Button
              isLoading={reactivateMutation.isPending}
              onClick={() => reactivateMutation.mutate(organization.id)}
            >
              Reactivate club
            </Button>
          )}
          {canFollow && (
            <Button
              variant={isFollowing ? "secondary" : "outline"}
              aria-pressed={isFollowing}
              isLoading={followMutation.isPending}
              onClick={() => followMutation.mutate({ id: organization.id, follow: !isFollowing })}
            >
              {isFollowing ? "Following" : "Follow"}
            </Button>
          )}
          <Button
            variant="tertiary"
            aria-label="Report this club"
            onClick={() => setIsReportOpen(true)}
          >
            Report
          </Button>
          {isPendingApproval && (
            <>
              <StatusBadge status="request_pending" />
              <p className="text-small text-muted">An officer will review your request.</p>
            </>
          )}
          {isMember && (
            <>
              <StatusBadge status="member" />
              {!isCourseSpace && (
                <Button
                  variant="tertiary"
                  isLoading={leaveMutation.isPending}
                  onClick={() => leaveMutation.mutate(organization.id)}
                >
                  Leave club
                </Button>
              )}
            </>
          )}
        </div>
        {(joinMutation.isError ||
          leaveMutation.isError ||
          followMutation.isError ||
          reactivateMutation.isError) && (
          <p role="alert" className="text-small text-danger-text">
            That did not go through. Try again.
          </p>
        )}
      </header>

      {canManage && !isCourseSpace && <ClubRenewalBanner slug={organization.slug} />}

      <Tabs
        label="Club sections"
        idPrefix="club"
        tabs={tabs}
        value={activeTab}
        onChange={(id) => setSelectedTab(id as ClubTab)}
      />

      <div {...tabPanelProps("club", activeTab)} className="pt-4">
        {activeTab === "overview" && (
          <div className="space-y-8">
            {/* The checklist comes first, so an officer sees what the page still needs. */}
            <ClubSetupChecklist
              organization={organization}
              onEdit={() => setEditingOrg(organization)}
            />
            {/* Updates are for members and managers, so visitors do not see the section. */}
            {(isMember || canManage) && (
              <ClubUpdates organization={organization} canManage={canManage} />
            )}
            <ClubOverview
              showTermEnd={canManage}
              organization={organization}
              officers={rosterVisible ? officers : null}
              isLoadingOfficers={isLoadingMembers}
            />
          </div>
        )}
        {activeTab === "events" && (
          <div className="space-y-8">
            <CourseSpaceEvents organization={organization} canCreate={isCourseSpace && canManage} />
            {isCourseSpace && canManage && organization.course && (
              <CourseAttendancePanel course={organization.course} />
            )}
          </div>
        )}
        {activeTab === "members" && (
          <div className="space-y-8">
            <ClubMembersPanel
              active={regularMembers}
              removed={removedMembers}
              isLoadingRemoved={isLoadingRemoved}
              updatingId={updateMemberStatusMutation.isPending ? updatingMemberId : null}
              onUpdate={handleUpdateMember}
              onMakeOfficer={canAppoint ? setNominee : undefined}
            />
            {canManage && (
              <OfficerPositionsPanel
                organization={organization}
                isStaff={isStaff}
                canAppoint={canAppoint}
                officers={officers}
                nominee={nominee}
                onNomineeDone={() => setNominee(null)}
              />
            )}
            {canManage && <ClubActivityPanel key={organization.id} orgId={organization.id} />}
          </div>
        )}
        {activeTab === "requests" && (
          <ClubRequestsPanel
            requests={pendingMembers}
            isLoading={isLoadingPending}
            updatingId={updateMemberStatusMutation.isPending ? updatingMemberId : null}
            onDecide={handleUpdateMember}
          />
        )}
      </div>

      <ClubEditModal
        organization={editingOrg}
        isOpen={Boolean(editingOrg)}
        onClose={() => setEditingOrg(null)}
      />

      <ReportContentModal
        isOpen={isReportOpen}
        onClose={() => setIsReportOpen(false)}
        targetType="organization"
        targetId={organization.id}
        targetTitle={organization.name}
      />

      <ClubArchiveModal
        organization={organization}
        isOpen={isArchiveModalOpen}
        onClose={() => setIsArchiveModalOpen(false)}
        onArchived={() => {
          setIsArchiveModalOpen(false);
          navigate(backPath);
        }}
      />
    </div>
  );
};
