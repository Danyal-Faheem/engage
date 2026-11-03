import { Check, Clock, Copy, KeyRound, MapPin, Plus, Users } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useState } from "react";
import { useAuth } from "../../hooks/useAuth";
import { useCancelRsvpMutation, useRsvpMutation } from "../../hooks/useEvents";
import { formatEventSchedule, resolveTimeZone } from "../../lib/eventTime";
import { eventCategoryLabel } from "../../lib/labels";
import { microTapScale } from "../../lib/motion";
import type { CampusEvent } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { StatusBadge } from "../common/StatusBadge";

export interface EventCardProps {
  event: CampusEvent;
  onOpenCheckIn: (event: CampusEvent) => void;
  onOpenOfficerRoster: (event: CampusEvent) => void;
  onClickDetails?: (event: CampusEvent) => void;
}

/**
 * Event card displaying Apple Calendar date tile, humanized time,
 * direct on-card Officer PIN banner, and 1-tap attendee check-in/RSVP.
 */
export const EventCard: React.FC<EventCardProps> = ({
  event,
  onOpenCheckIn,
  onOpenOfficerRoster,
  onClickDetails,
}) => {
  const { user } = useAuth();
  const [copied, setCopied] = useState(false);
  const rsvpMutation = useRsvpMutation();
  const cancelRsvpMutation = useCancelRsvpMutation();

  const isRegistered = Boolean(event.is_registered);
  const isPending = rsvpMutation.isPending || cancelRsvpMutation.isPending;

  // Determine officer/admin management rights for this event
  const isOfficerOrAdmin = Boolean(user?.is_staff || event.can_manage);

  const eventDate = new Date(event.starts_at);
  const eventZone = resolveTimeZone(event.timezone);
  const monthName = eventDate
    .toLocaleString("en-US", { month: "short", timeZone: eventZone })
    .toUpperCase();
  const dayNumber = eventDate.toLocaleString("en-US", { day: "numeric", timeZone: eventZone });
  const humanSchedule = formatEventSchedule(event.starts_at, event.ends_at, event.timezone);

  const handleCopyPin = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (event.checkin_pin) {
      navigator.clipboard
        .writeText(event.checkin_pin)
        .then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 2000);
        })
        .catch(() => {});
    }
  };

  const handleToggleRsvp = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (isRegistered) {
      cancelRsvpMutation.mutate(event.id);
    } else {
      rsvpMutation.mutate(event.id);
    }
  };

  return (
    <motion.article
      onClick={(e) => {
        if ((e.target as HTMLElement).closest("button, a, input, select, textarea")) {
          return;
        }
        onClickDetails?.(event);
      }}
      className="group rounded-card bg-surface-raised border border-border p-5 flex flex-col justify-between transition-colors cursor-pointer hover:bg-surface-subtle hover:border-control"
    >
      <div>
        {/* Header: Apple Calendar Date Tile & Host Org */}
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="flex items-center gap-3">
            {/* Apple Calendar date tile */}
            <div className="w-12 h-14 rounded-xl overflow-hidden border border-border bg-surface-raised flex flex-col items-center justify-between text-center flex-shrink-0">
              <div className="w-full bg-danger py-0.5 text-[10px] font-bold text-on-danger uppercase tracking-wider leading-none">
                {monthName}
              </div>
              <div className="flex-1 flex items-center justify-center font-extrabold text-base text-text leading-none">
                {dayNumber}
              </div>
            </div>

            <div className="flex items-center gap-2">
              <OrganizationLogo
                name={event.organization.name}
                logoUrl={event.organization.logo_url}
                decorative
                className="w-5 h-5 rounded-md border border-border"
                textClassName="text-[9px]"
              />
              <span className="text-xs font-semibold text-muted line-clamp-1">
                {event.organization.name}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            {event.status === "draft" && <StatusBadge status="draft" />}
            {event.status === "cancelled" && <StatusBadge status="cancelled" />}
            <Badge variant={event.category}>{eventCategoryLabel(event.category)}</Badge>
          </div>
        </div>

        {/* Title & Description */}
        <h3 className="text-base font-bold text-text tracking-tight line-clamp-2">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onClickDetails?.(event);
            }}
            className="text-left font-bold text-text group-hover:text-muted transition-colors focus-visible:underline"
          >
            {event.title}
          </button>
        </h3>
        <p className="text-xs text-muted mt-1 line-clamp-2 leading-relaxed">{event.description}</p>

        {/* Direct Officer PIN Display Banner */}
        {isOfficerOrAdmin && (
          <div className="my-3.5 p-3 rounded-xl bg-warning-bg border border-warning/30 flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-warning-text">Event PIN:</span>
              <span className="font-mono font-bold text-sm tracking-widest px-2.5 py-0.5 rounded-lg bg-surface-raised border border-warning/30 text-text">
                {event.checkin_pin ?? "----"}
              </span>
            </div>

            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="outline"
                onClick={handleCopyPin}
                className="text-xs h-7 px-2.5 bg-surface-raised border-warning/30 text-text hover:bg-surface-subtle"
              >
                {copied ? (
                  <>
                    <Check className="w-3.5 h-3.5 text-success-text" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="w-3.5 h-3.5 text-muted" />
                    <span>Copy PIN</span>
                  </>
                )}
              </Button>

              <Button
                size="sm"
                variant="ghost"
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenOfficerRoster(event);
                }}
                className="text-xs h-7 px-2 text-text hover:bg-surface-subtle"
              >
                <Users className="w-3.5 h-3.5" />
                <span>Roster</span>
              </Button>
            </div>
          </div>
        )}

        {/* Event Logistics Metadata */}
        <div className="mt-4 space-y-1.5 text-xs text-muted">
          <div className="flex items-center gap-2">
            <Clock className="w-3.5 h-3.5 text-muted flex-shrink-0" />
            <span>{humanSchedule}</span>
          </div>
          <div className="flex items-center gap-2">
            <MapPin className="w-3.5 h-3.5 text-muted flex-shrink-0" />
            <span className="line-clamp-1">{event.location}</span>
          </div>
          <div className="flex items-center gap-2">
            <Users className="w-3.5 h-3.5 text-muted flex-shrink-0" />
            <span>
              <strong className="text-text">{event.active_registrations_count}</strong>
              {event.capacity ? ` / ${event.capacity} capacity` : " attending"}
            </span>
          </div>
        </div>
      </div>

      {/* Footer Actions: RSVP and check-in only apply to published events */}
      {event.status === "published" && (
        <div className="mt-5 pt-4 border-t border-border flex items-center justify-between gap-2">
          {/* Check-In Keypad Button */}
          <motion.div whileTap={microTapScale}>
            <Button
              size="sm"
              variant="outline"
              onClick={(e) => {
                e.stopPropagation();
                onOpenCheckIn(event);
              }}
              className="text-xs px-3 py-1.5 rounded-lg gap-1.5"
            >
              <KeyRound className="w-3.5 h-3.5 text-warning-text" />
              <span>Check In</span>
              <span className="sr-only"> for {event.title}</span>
            </Button>
          </motion.div>

          {/* RSVP Primary Button */}
          <motion.div whileTap={microTapScale}>
            <Button
              size="sm"
              variant={isRegistered ? "secondary" : "primary"}
              isLoading={isPending}
              onClick={handleToggleRsvp}
              className="text-xs px-3.5 py-1.5 rounded-lg"
            >
              {isRegistered ? (
                <>
                  <Check className="w-3.5 h-3.5 text-success-text" />
                  <span>RSVP'd</span>
                  <span className="sr-only">, cancel RSVP for {event.title}</span>
                </>
              ) : (
                <>
                  <Plus className="w-3.5 h-3.5" />
                  <span>RSVP</span>
                  <span className="sr-only"> to attend {event.title}</span>
                </>
              )}
            </Button>
          </motion.div>
        </div>
      )}
    </motion.article>
  );
};
