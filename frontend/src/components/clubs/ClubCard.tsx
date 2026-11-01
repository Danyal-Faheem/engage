import { Check, Clock, Plus } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useJoinOrganization, useLeaveOrganization } from "../../hooks/useOrganizations";
import { cardHover, microTapScale } from "../../lib/motion";
import type { Organization } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";

export interface ClubCardProps {
  organization: Organization;
  onOpenDetails?: (org: Organization) => void;
}

const CATEGORY_NAMES: Record<string, string> = {
  tech: "Technology",
  academic: "Academic",
  arts: "Arts & Culture",
  sports: "Sports & Rec",
  cultural: "Cultural",
  service: "Community Service",
  social: "Social",
};

/**
 * Club catalog card featuring semantic Link navigation with stretched overlay,
 * single elevation, crisp borders, refined typography, and decoupled membership controls.
 */
export const ClubCard: React.FC<ClubCardProps> = ({ organization, onOpenDetails }) => {
  const contextId = useCourseContext() ?? undefined;
  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();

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

  const categoryLabel =
    CATEGORY_NAMES[organization.category] ??
    organization.category.charAt(0).toUpperCase() + organization.category.slice(1);

  return (
    <motion.div
      whileHover={cardHover}
      className="group relative flex flex-col justify-between rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-5 overflow-hidden transition-colors"
    >
      <div>
        {/* Top Row: Club Emblem & Officer Badge only */}
        <div className="flex items-start justify-between gap-3 mb-3.5">
          <div className="w-13 h-13 rounded-2xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200/80 dark:border-stone-700/80 flex-shrink-0">
            <img
              src={organization.logo_url}
              alt={organization.name}
              className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
              loading="lazy"
            />
          </div>

          {organization.is_officer && (
            <Badge variant="officer" size="sm">
              Officer
            </Badge>
          )}
        </div>

        {/* Club Title and 1-Line Tagline with Stretched Navigation Overlay */}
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
        <p className="text-xs text-stone-500 dark:text-stone-400 mt-1 line-clamp-1 leading-relaxed">
          {organization.tagline}
        </p>

        {/* Inline Metadata */}
        <p className="text-xs text-stone-500 dark:text-stone-400 mt-2 font-medium">
          {categoryLabel} · {organization.member_count} members
        </p>
      </div>

      {/* Footer: Tactile Join / Joined Action above stretched overlay */}
      <div className="mt-5 pt-4 border-t border-stone-100 dark:border-stone-800/80 flex items-center justify-end relative z-10">
        <motion.div whileTap={microTapScale}>
          <Button
            size="sm"
            variant={isMember ? "secondary" : isPendingApproval ? "outline" : "primary"}
            isLoading={isPending}
            disabled={isPendingApproval}
            onClick={handleToggleMembership}
            className="text-xs px-3.5 py-1.5 rounded-lg"
            aria-label={
              isMember
                ? `Leave ${organization.name}`
                : isPendingApproval
                  ? `Membership request pending for ${organization.name}`
                  : `Join ${organization.name}`
            }
          >
            {isMember ? (
              <>
                <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                <span>Joined</span>
              </>
            ) : isPendingApproval ? (
              <>
                <Clock className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" />
                <span>Pending</span>
              </>
            ) : (
              <>
                <Plus className="w-3.5 h-3.5" />
                <span>Join</span>
              </>
            )}
          </Button>
        </motion.div>
      </div>
    </motion.div>
  );
};
