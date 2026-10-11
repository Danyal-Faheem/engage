import { Check, Plus, Users } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useJoinOrganization, useLeaveOrganization } from "../../hooks/useOrganizations";
import { cardHover, microTapScale } from "../../lib/motion";
import type { Organization } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";

export interface ClubCardProps {
  organization: Organization;
  onOpenDetails: (org: Organization) => void;
}

/**
 * Interactive club catalog card featuring Apple-style hover lift,
 * member counts, category badge, and 1-click join/leave action.
 */
export const ClubCard: React.FC<ClubCardProps> = ({ organization, onOpenDetails }) => {
  const joinMutation = useJoinOrganization();
  const leaveMutation = useLeaveOrganization();

  const isMember = Boolean(organization.is_member);
  const isPending = joinMutation.isPending || leaveMutation.isPending;

  const handleToggleMembership = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (isMember) {
      leaveMutation.mutate(organization.id);
    } else {
      joinMutation.mutate(organization.id);
    }
  };

  return (
    <motion.div
      whileHover={cardHover}
      onClick={() => onOpenDetails(organization)}
      className="group relative flex flex-col justify-between rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-5 shadow-xs hover:shadow-md transition-shadow cursor-pointer overflow-hidden"
    >
      <div>
        {/* Top Header: Logo & Category */}
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="w-14 h-14 rounded-2xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200/60 dark:border-stone-700/60 flex-shrink-0 shadow-xs">
            <img
              src={organization.logo_url}
              alt={organization.name}
              className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
              loading="lazy"
            />
          </div>
          <div className="flex flex-col items-end gap-1">
            <Badge variant={organization.category}>{organization.category}</Badge>
            {organization.is_officer && (
              <Badge variant="officer" size="sm">
                Officer
              </Badge>
            )}
          </div>
        </div>

        {/* Club Details */}
        <h3 className="text-base font-bold text-stone-900 dark:text-stone-100 tracking-tight line-clamp-1 group-hover:text-amber-600 dark:group-hover:text-amber-400 transition-colors">
          {organization.name}
        </h3>
        <p className="text-xs text-stone-500 dark:text-stone-400 mt-1 line-clamp-2 leading-relaxed">
          {organization.tagline}
        </p>
      </div>

      {/* Footer: Member Count & Action */}
      <div className="mt-5 pt-4 border-t border-stone-100 dark:border-stone-800/80 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs text-stone-500 dark:text-stone-400">
          <Users className="w-3.5 h-3.5 text-stone-400" />
          <span className="font-semibold text-stone-700 dark:text-stone-300">
            {organization.member_count}
          </span>
          <span>members</span>
        </div>

        <motion.div whileTap={microTapScale}>
          <Button
            size="sm"
            variant={isMember ? "secondary" : "primary"}
            isLoading={isPending}
            onClick={handleToggleMembership}
            className="text-xs px-3 py-1.5 rounded-lg"
          >
            {isMember ? (
              <>
                <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                <span>Joined</span>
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
