import type React from "react";
import { useCourseContext } from "../../context/CourseContext";
import { useJoinOrganization } from "../../hooks/useOrganizations";
import { organizationCategoryLabel } from "../../lib/labels";
import { pluralize } from "../../lib/utils";
import type { Organization, OrganizationShort } from "../../types";
import { Button } from "../common/Button";
import { ListRow } from "../common/ListRow";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { membershipStatusKind, StatusBadge } from "../common/StatusBadge";

/**
 * What a club row needs to render. Recommendation rows carry only the summary fields, so the
 * rest are optional and the row hides whatever is missing.
 */
export type ClubRowOrganization = OrganizationShort & Partial<Organization>;

/** Props for {@link ClubRow}. */
export interface ClubRowProps {
  organization: ClubRowOrganization;
  /** Peer count shown as the second meta item on recommendations, such as "5+ people in your courses". */
  peerBucketBadge?: string;
}

/**
 * Club list row: name first, then category and member count, a status label (Member or Request
 * pending) and, where the student can join, one primary "Join club" action. Members and pending
 * requests get no action; leaving lives on the club page. Course spaces never offer Join,
 * because enrolment decides their members. A club without a logo shows its initials on its tone.
 *
 * Render inside a `ul`.
 *
 * @param props - The organization and optional recommendation label.
 * @returns A list row for the club directory and the recommendations list.
 */
export const ClubRow: React.FC<ClubRowProps> = ({ organization, peerBucketBadge }) => {
  const contextId = useCourseContext() ?? undefined;
  const joinMutation = useJoinOrganization();

  const isCourseSpace = organization.kind === "course_space";
  const statusKind =
    membershipStatusKind(organization.membership_status) ??
    (organization.is_member ? "member" : null);
  const canJoin = !isCourseSpace && statusKind === null;

  const targetPath = contextId
    ? `/c/${contextId}/clubs/${organization.slug}`
    : `/clubs/${organization.slug}`;

  const kindLabel = isCourseSpace
    ? "Course space"
    : organizationCategoryLabel(organization.category);
  const facts =
    typeof organization.member_count === "number"
      ? `${kindLabel} · ${organization.member_count} ${pluralize(organization.member_count, "member")}`
      : kindLabel;

  // Keep the "kind · count" fact whole so its "·" never ends or starts a wrapped line.
  const factsItem = (
    <span key="facts" className="whitespace-nowrap">
      {facts}
    </span>
  );
  // A peer badge (on recommendations) takes the second slot. Otherwise the meeting time does.
  const secondItem = peerBucketBadge || organization.meeting_info || null;
  const meta = secondItem ? [factsItem, secondItem] : [factsItem];

  return (
    <ListRow
      to={targetPath}
      title={organization.name}
      meta={meta}
      leading={
        <OrganizationLogo
          name={organization.name}
          logoUrl={organization.logo_url}
          decorative
          className="size-10 rounded-control border border-border"
        />
      }
      status={statusKind ? <StatusBadge status={statusKind} /> : undefined}
      action={
        canJoin ? (
          <div className="flex flex-col items-end gap-1">
            <Button
              size="lg"
              isLoading={joinMutation.isPending}
              onClick={() => joinMutation.mutate(organization.id)}
            >
              {/* The accessible name starts with the visible label, so speech input can target it. */}
              <span>Join club</span>
              <span className="sr-only"> {organization.name}</span>
            </Button>
            {joinMutation.isError && (
              <p role="alert" className="text-small text-danger-text">
                Could not join. Try again.
              </p>
            )}
          </div>
        ) : undefined
      }
    />
  );
};
