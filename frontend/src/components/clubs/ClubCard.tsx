import { Check, Clock, Plus } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useJoinOrganization, useLeaveOrganization } from "../../hooks/useOrganizations";
import { organizationCategoryLabel } from "../../lib/labels";
import { cardHover, microTapScale } from "../../lib/motion";
import { pluralize } from "../../lib/utils";
import type { Organization, OrganizationShort } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { OrganizationLogo } from "../common/OrganizationLogo";

/**
 * What a card needs to render. Recommendation rows carry only the summary fields, so the rest
 * are optional and the card hides whatever is missing.
 */
export type ClubCardOrganization = OrganizationShort & Partial<Organization>;

export interface ClubCardProps {
  organization: ClubCardOrganization;
  onOpenDetails?: (org: ClubCardOrganization) => void;
  /** Peer count label shown on recommendation cards, such as "5+ people in your courses". */
  peerBucketBadge?: string;
}

/**
 * Club catalog card with a stretched navigation link, a join or leave control for clubs, and a
 * status line instead of any control for course spaces, which take members from enrolment.
 *
 * @param props - The organization and optional recommendation label.
 * @returns Card element for the club directory and recommendation rail.
 */
export const ClubCard: React.FC<ClubCardProps> = ({
  organization,
  onOpenDetails,
  peerBucketBadge,
}) => {
  const contextId = useCourseContext() ?? undefined;
  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();

  const isCourseSpace = organization.kind === "course_space";
  const isMember = Boolean(organization.is_member);
  const isPendingApproval = organization.membership_status === "pending";
  const isPending = joinMutation.isPending || leaveMutation.isPending;

  const targetPath = contextId
    ? `/c/${contextId}/clubs/${organization.slug}`
    : `/clubs/${organization.slug}`;

  const handleToggleMembership = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (isPendingApproval) return;
    if (isMember) {
      leaveMutation.mutate(organization.id);
    } else {
      joinMutation.mutate(organization.id);
    }
  };

  const categoryLabel = organizationCategoryLabel(organization.category);

  return (
    <motion.div
      whileHover={cardHover}
      className="group relative flex h-full flex-col justify-between rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-5 overflow-hidden transition-colors"
    >
      <div>
        {/* Top row: emblem plus badges */}
        <div className="flex items-start justify-between gap-3 mb-3.5">
          <div className="w-13 h-13 rounded-2xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200/80 dark:border-stone-700/80 flex-shrink-0">
            <OrganizationLogo
              name={organization.name}
              logoUrl={organization.logo_url}
              className="w-full h-full group-hover:scale-105 transition-transform duration-300"
            />
          </div>

          <div className="flex flex-col items-end gap-1.5">
            {peerBucketBadge && (
              <span className="text-[10px] font-bold text-amber-900 dark:text-amber-200 bg-amber-100/90 dark:bg-amber-950/80 px-2 py-0.5 rounded-full border border-amber-300/60 dark:border-amber-700/60">
                {peerBucketBadge}
              </span>
            )}
            {isCourseSpace && (
              <Badge variant="course_space" size="sm">
                Course space
              </Badge>
            )}
            {organization.is_officer && (
              <Badge variant="officer" size="sm">
                Officer
              </Badge>
            )}
          </div>
        </div>

        {/* Club title and one-line tagline, with the stretched navigation overlay */}
        <h3 className="text-base font-bold text-stone-900 dark:text-stone-100 tracking-tight line-clamp-1 group-hover:text-stone-600 dark:group-hover:text-stone-300 transition-colors">
          <Link
            to={targetPath}
            onClick={() => onOpenDetails?.(organization)}
            className="focus-visible:outline-none focus-visible:underline"
            aria-label={`${organization.name} - ${organization.tagline || categoryLabel}`}
          >
            <span className="absolute inset-0 z-0" aria-hidden="true" />
            {organization.name}
          </Link>
        </h3>
        {organization.tagline && (
          <p className="text-xs text-stone-500 dark:text-stone-400 mt-1 line-clamp-1 leading-relaxed">
            {organization.tagline}
          </p>
        )}

        {/* Inline metadata */}
        <p className="text-xs text-stone-500 dark:text-stone-400 mt-2 font-medium">
          {categoryLabel}
          {typeof organization.member_count === "number" &&
            ` · ${organization.member_count} ${pluralize(organization.member_count, "member")}`}
        </p>
      </div>

      {/* Footer: a join or leave action for clubs, a status line for course spaces */}
      <div className="mt-5 pt-4 border-t border-stone-100 dark:border-stone-800/80 flex items-center justify-end relative z-10">
        {isCourseSpace ? (
          <span className="text-[11px] font-medium text-stone-600 dark:text-stone-300">
            {isMember ? "You are in this space" : "Joins through enrolment"}
          </span>
        ) : (
          <motion.div whileTap={microTapScale}>
            <Button
              size="sm"
              variant={isMember ? "secondary" : isPendingApproval ? "outline" : "primary"}
              isLoading={isPending}
              disabled={isPendingApproval}
              onClick={handleToggleMembership}
              className="text-xs px-3.5 py-1.5 rounded-lg"
            >
              {/* Each accessible name starts with the visible label, so speech input can target it. */}
              {isMember ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                  <span>Joined</span>
                  <span className="sr-only">, leave {organization.name}</span>
                </>
              ) : isPendingApproval ? (
                <>
                  <Clock className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" />
                  <span>Pending</span>
                  <span className="sr-only"> approval for {organization.name}</span>
                </>
              ) : (
                <>
                  <Plus className="w-3.5 h-3.5" />
                  <span>Join</span>
                  <span className="sr-only"> {organization.name}</span>
                </>
              )}
            </Button>
          </motion.div>
        )}
      </div>
    </motion.div>
  );
};
